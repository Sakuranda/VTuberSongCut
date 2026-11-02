#!/usr/bin/env python3
"""Exercise the real CPU server container with its default TOTP authentication.

Credentials and enrollment are ephemeral CI fixtures. Enrollment stays inside the
container; subprocess output and authentication response bodies are never logged.
"""
from __future__ import annotations

import argparse
import base64
from http.cookiejar import CookieJar
import io
import json
from pathlib import Path
import re
import subprocess
import urllib.error
import urllib.request
import wave


class Client:
    def __init__(self, origin):
        self.origin = origin.rstrip('/')
        self.cookies = CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))

    def request(self, path, method='GET', data=None, headers=None):
        request = urllib.request.Request(self.origin + path, data=data, method=method, headers=headers or {})
        try:
            return self.opener.open(request, timeout=120)
        except urllib.error.HTTPError as error:
            return error


def expect(response, status, label):
    if response.status != status:
        # Never include response bodies: auth responses may carry session material.
        raise RuntimeError(f'{label}: expected HTTP {status}, received {response.status}')
    return response


def compose(env_file, *arguments):
    return subprocess.run(['docker', 'compose', '--env-file', str(env_file), *arguments],
                          check=True, capture_output=True, text=True)


def enroll_code(env_file):
    """Use the operator CLI, then return only a code, deleting the private bundle."""
    bundle = '/tmp/songcut-smoke-enrollment.json'
    try:
        compose(env_file, 'exec', '-T', 'songcut', 'python', '-m', 'studio.authentication',
                'enroll', '--default-admin', '--output', bundle)
        result = compose(env_file, 'exec', '-T', 'songcut', 'python', '-c',
                         'import json,time; from pathlib import Path; '
                         'from studio.authentication import totp; '
                         f'p=Path({bundle!r}); '
                         'print(totp(json.loads(p.read_text())["secret"], time.time()))')
        code = result.stdout.strip()
        if not re.fullmatch(r'[0-9]{6}', code):
            raise RuntimeError('Container did not generate a six-digit smoke code')
        return code
    finally:
        compose(env_file, 'exec', '-T', 'songcut', 'python', '-c',
                f'from pathlib import Path; Path({bundle!r}).unlink(missing_ok=True)')


def smoke(env_file):
    env = dict(line.split('=', 1) for line in env_file.read_text().splitlines() if line and not line.startswith('#'))
    origin = env['SONGCUT_PUBLIC_ORIGIN']
    anonymous, session = Client(origin), Client(origin)
    expect(anonymous.request('/api/health'), 200, 'public health')
    shell = expect(anonymous.request('/'), 200, 'public login shell')
    if b'<!doctype html>' not in shell.read().lower():
        raise RuntimeError('Built web login shell is missing')
    status = json.load(expect(anonymous.request('/api/auth/status'), 200, 'auth status'))
    if status['mode'] != 'totp' or status['authenticated'] or not status['setup_required']:
        raise RuntimeError('Fresh container must use unconfigured default TOTP authentication')
    protected = ['/api/session', '/api/projects', '/api/models', '/api/training/datasets',
                 '/api/projects/missing/media', '/api/models/missing/download', '/api/artifacts/missing/clip.mp4']
    for path in protected:
        expect(anonymous.request(path), 401, f'anonymous {path}')
    basic = base64.b64encode((env['SONGCUT_SERVER_USERNAME'] + ':' + env['SONGCUT_SERVER_PASSWORD']).encode()).decode()
    expect(anonymous.request('/api/projects', headers={'Authorization': 'Basic ' + basic}), 401, 'Basic bypass blocked')

    code = enroll_code(env_file)
    payload = json.dumps({'username': env['SONGCUT_SERVER_USERNAME'],
                          'password': env['SONGCUT_SERVER_PASSWORD'], 'code': code}).encode()
    login_headers = {'Content-Type': 'application/json', 'Origin': origin}
    expect(anonymous.request('/api/auth/login', 'POST', payload,
                            {**login_headers, 'Origin': 'https://attacker.invalid'}), 403, 'cross-origin login blocked')
    login = expect(session.request('/api/auth/login', 'POST', payload, login_headers), 200, 'TOTP login')
    cookie = login.headers.get('Set-Cookie', '').lower()
    if 'httponly' not in cookie or 'samesite=lax' not in cookie or not list(session.cookies):
        raise RuntimeError('Login did not establish the protected session cookie')
    status = json.load(expect(session.request('/api/auth/status'), 200, 'authenticated status'))
    if not status['authenticated'] or status['setup_required'] or status['mode'] != 'totp':
        raise RuntimeError('TOTP cookie session is not authenticated')
    expect(anonymous.request('/api/auth/login', 'POST', payload, login_headers), 401, 'TOTP replay blocked')
    expect(anonymous.request('/api/projects'), 401, 'anonymous session isolation')
    token = json.load(expect(session.request('/api/session'), 200, 'session CSRF token'))['token']
    expect(session.request('/api/training/datasets', 'POST', b'{}', {'Content-Type': 'application/json'}),
           403, 'missing CSRF blocked')
    expect(session.request('/api/session', headers={'Origin': 'https://attacker.invalid'}), 403, 'foreign origin blocked')
    expect(session.request('/api/projects', headers={'Host': 'attacker.invalid'}), 400, 'foreign host blocked')
    capabilities = json.load(expect(session.request('/api/capabilities'), 200, 'media capabilities'))
    if not all(capabilities[key] for key in ('ffmpeg', 'ffprobe', 'subtitle_burn', 'detector_ready')):
        raise RuntimeError('Required FFmpeg/media capabilities are unavailable')
    models = json.load(expect(session.request('/api/models'), 200, 'model runtime'))
    if not models['engine_ready'] or not any(d['id'] == 'cpu' and d['available'] for d in models['devices']):
        raise RuntimeError('CPU model engine is unavailable')
    audio = io.BytesIO()
    with wave.open(audio, 'wb') as output:
        output.setparams((1, 2, 16000, 16000, 'NONE', 'not compressed'))
        output.writeframes(b'\0\0' * 16000)
    boundary = 'SongCutSmokeBoundary'
    multipart = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="smoke.wav"\r\n'
                 'Content-Type: audio/wav\r\n\r\n').encode() + audio.getvalue() + f'\r\n--{boundary}--\r\n'.encode()
    response = expect(session.request('/api/projects/upload', 'POST', multipart,
                      {'Content-Type': f'multipart/form-data; boundary={boundary}', 'x-studio-token': token}), 201, 'media upload')
    project = json.load(response)
    path = f"/api/projects/{project['id']}/media"
    expect(anonymous.request(path), 401, 'private media protected')
    media = expect(session.request(path, headers={'Range': 'bytes=0-3'}), 206, 'media range')
    if media.read() != b'RIFF':
        raise RuntimeError('Media range did not return the uploaded WAV header')
    compose(env_file, 'restart', 'songcut')
    compose(env_file, 'up', '-d', '--no-build', '--wait', '--wait-timeout', '90')
    persisted = json.load(expect(session.request(f"/api/projects/{project['id']}"), 200, 'persisted cookie and project'))
    if persisted['id'] != project['id']:
        raise RuntimeError('Uploaded project did not survive container restart')
    expect(anonymous.request(path), 401, 'private media protected after restart')
    expect(session.request('/api/auth/logout', 'POST'), 403, 'logout requires CSRF')
    expect(session.request('/api/auth/logout', 'POST', headers={'x-studio-token': token, 'Origin': origin}), 200, 'logout')
    expect(session.request('/api/projects'), 401, 'logout revokes session')
    print('Real Docker smoke passed: login shell, TOTP cookie auth, replay/CSRF protection, CPU engine, FFmpeg, upload, Range media, persistent workspace/session, logout.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', type=Path, default=Path('.env.server'))
    smoke(parser.parse_args().env_file)
