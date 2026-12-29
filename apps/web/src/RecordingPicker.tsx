import { useState } from "react";
import type { Recording, Project, TrainingDataset } from "./api";
import { Modal } from "./Output";
import { mediaInfo } from "./SessionDetail";

export function RecordingPicker({
  items,
  projects,
  dataset,
  trial,
  busy,
  error,
  onPick,
  onClose,
}: {
  items: Recording[];
  projects: Project[];
  dataset: TrainingDataset;
  trial: boolean;
  busy: boolean;
  error: string;
  onPick: (id: string, clips: boolean) => void;
  onClose: () => void;
}) {
  const [all, setAll] = useState(false);
  const [clips, setClips] = useState(false);
  const [query, setQuery] = useState("");
  const available = items.filter(
    (item) =>
      item.status !== "recording" &&
      (all ||
        !dataset.character_id ||
        item.character_id === dataset.character_id) &&
      !dataset.samples.some((sample) => sample.recording_id === item.id) &&
      item.name.toLowerCase().includes(query.trim().toLowerCase()),
  );
  return (
    <Modal
      title={trial ? "选一场未训练录播试切" : "从录播库选择已有录播"}
      onClose={() => {
        if (!busy) onClose();
      }}
    >
      <div className="dialog-body picker-body">
        <p>仅只读引用 NAS 已有录播，不上传、不复制原始文件</p>
        <div className="nas-actions">
          <input
            type="search"
            aria-label="搜索已有录播"
            placeholder="搜索场次"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
          {dataset.character_id && (
            <label>
              <input
                type="checkbox"
                checked={all}
                onChange={(event) => setAll(event.target.checked)}
              />
              显示全部人物
            </label>
          )}
        </div>
        {!trial && (
          <label>
            <input
              type="checkbox"
              checked={clips}
              onChange={(event) => setClips(event.target.checked)}
            />
            同时导入已有剪辑片段作为待确认正例
          </label>
        )}
        {error && (
          <p className="banner error" role="alert">
            {error}
          </p>
        )}
        {!available.length && <p>没有符合条件的未引用场次。</p>}
        {available.map((item) => (
          <div key={item.id} className="song-line">
            <strong>
              {item.character_name || "未归类"} · {item.name}
            </strong>
            <small>
              {mediaInfo(
                item,
                projects.find((project) => project.id === item.project_id),
              )}{" "}
              · {item.clips} 首
            </small>
            <button disabled={busy} onClick={() => onPick(item.id, clips)}>
              {busy ? "处理中…" : trial ? "打开试切" : "引用此场"}
            </button>
          </div>
        ))}
      </div>
    </Modal>
  );
}
