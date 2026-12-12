"""Real two-step training -> model registration -> singing detection API smoke.
Uses synthetic media in an isolated temporary workspace, never adds a test model
or synthetic annotations to the user's normal model library.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import time
from fastapi.testclient import TestClient
from studio.api import create_app
from studio.config import Settings
from studio.adapters.media import FFmpegMedia

root = Path(__file__).resolve().parents[1]
output = root / "var/smoke"
output.mkdir(parents=True, exist_ok=True)
media = FFmpegMedia()


def smoke(directory, mode):
    work = Path(directory)
    config = Settings(root=root, data=work / "data", upstream=root / "upstream/AutoSlicer-v2", checkpoint=work / "absent.pt")
    with TestClient(create_app(config)) as client:
        headers = {"X-Studio-Token": client.get('/api/session').json()['token']}
        def post(path, **kwargs):
            response = client.post(path, headers=headers, **kwargs)
            response.raise_for_status()
            return response.json()
        dataset = post('/api/training/datasets', json={"name": "合成流程验收", "target_name": "合成信号（不是真实主播）"})
        url = '/api/training/datasets/' + dataset['id']
        splits = ('train', 'validation') if mode == 'full' else ('train',)
        for index, split in enumerate(splits):
            if mode == 'full':
                source = work / f'{split}.wav'
                media.run(['-f', 'lavfi', '-i', f'sine=frequency={440+index*83}:sample_rate=16000', '-t', '8', str(source)])
                regions = [{"start_ms": 0, "end_ms": 3200, "label": "target"}, {"start_ms": 5000, "end_ms": 7000, "label": "other"}]
            else:
                source = work / 'single.mp4'
                media.run(['-f', 'lavfi', '-i', 'color=size=160x90:rate=25', '-f', 'lavfi', '-i',
                           'sine=frequency=330:sample_rate=44100', '-t', '12.8', '-c:v', 'libx264', '-c:a', 'aac', str(source)])
                regions = [{"start_ms": 640, "end_ms": 3840, "label": "target"},
                           {"start_ms": 5120, "end_ms": 7360, "label": "speech"},
                           {"start_ms": 9600, "end_ms": 12160, "label": "background"}]
            with source.open('rb') as stream:
                dataset = post(url + '/samples', data={"revision": dataset['revision']}, files={"file": (source.name, stream)})
            sample = dataset['samples'][-1]
            response = client.put(url + '/samples/' + sample['id'], headers=headers, json={
                "revision": dataset['revision'], "split": split, "reviewed": mode == 'full', "regions": regions})
            response.raise_for_status()
            dataset = response.json()
        payload = {"revision": dataset['revision'], "settings": {
            "device": "auto", "steps": 2, "batch_size": 1, "window_s": 4, "val_every": 1, "warmup": 0}}
        if mode == 'segments':
            payload['mode'] = mode
        job = post(url + '/train', json=payload)
        deadline = time.monotonic()+180
        while time.monotonic() < deadline:
            job = client.get('/api/training/jobs/' + job['id']).json()
            if job['status'] in {'succeeded', 'failed', 'cancelled', 'interrupted'}:
                break
            time.sleep(.25)
        assert job['status'] == 'succeeded', job
        model = job['model']
        assert model['origin'] == 'trained' and model['classes'] == 1
        assert job['mode'] == model['metadata']['mode'] == mode
        if mode == 'segments':
            import numpy as np
            cache = Path(job['directory']) / 'features'
            # Only 25 of 40 source frames should appear in the model inputs.
            for part, labels in (('train', [1] * 8 + [0] * 12), ('validation', [1] * 2 + [0] * 3)):
                assert np.load(cache / f'{part}.labels.npy').tolist() == labels
                assert np.load(cache / f'{part}.mel.npy').shape == (80, len(labels) * 16)
        assert len(job['history']) == 2
        downloaded = client.get('/api/models/' + model['id'] + '/download')
        assert downloaded.status_code == 200 and len(downloaded.content) > 1_000_000
        with source.open('rb') as stream:
            project = post('/api/projects/upload', files={'file': (source.name, stream)})
        project_url = '/api/projects/' + project['id']
        response = client.put(project_url, headers=headers, json={"revision": project['revision'], "clips": [],
                              "detector_model_id": model['id'], "detector_device": "auto"})
        response.raise_for_status()
        detect = post(project_url + '/detect')
        deadline = time.monotonic()+90
        while time.monotonic() < deadline:
            detect = next(x for x in client.get('/api/jobs').json() if x['id'] == detect['id'])
            if detect['status'] in {'succeeded', 'failed'}:
                break
            time.sleep(.25)
        assert detect['status'] == 'succeeded', detect
        assert detect['model_id'] == model['id'] and detect['model_sha256'] == model['sha256']
        report = {'mode': mode, 'material': 'synthetic sine waves; not a singer-quality assessment', 'training_status': job['status'],
                  'steps': 2, 'validation_rows': len(job['history']), 'model_bytes': model['size_bytes'],
                  'model_sha256': model['sha256'], 'detection_status': detect['status'], 'actual_detection_device': detect['device'],
                  'checks': ['HTTP upload and labels', 'separate original training process', 'finite model validation',
                             'registered trained model', 'download', 'explicit model selection', 'real detection with new checkpoint']}
        filename = 'training-report.json' if mode == 'full' else 'training-segments-report.json'
        (output / filename).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    for mode in ('segments', 'full'):
        with TemporaryDirectory(prefix='training-api-', dir=output) as directory:
            smoke(directory, mode)
