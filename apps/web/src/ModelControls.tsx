import { useRef, useState } from "react";
import {
  AudioLines,
  Check,
  CircleHelp,
  Import,
  MicVocal,
  UserRound,
} from "lucide-react";
import { api } from "./api";
import type {
  CharacterProfile,
  DetectorDevice,
  ModelCatalog,
  ModelInfo,
} from "./api";
import { characterDisplayLabel } from "./recordings";
import "./model-controls.css";

export function ModelSelector({
  modelId,
  device,
  catalog,
  character,
  disabled,
  onModel,
  onDevice,
  onTrain,
  onImport,
  onDetect,
  onBindCharacterModel,
}: {
  modelId: string | null;
  device: DetectorDevice;
  catalog: ModelCatalog | null;
  character?: CharacterProfile;
  disabled: boolean;
  onModel: (id: string | null) => void;
  onDevice: (id: DetectorDevice) => void;
  onTrain: () => void;
  onImport: () => void;
  onDetect?: () => void;
  onBindCharacterModel?: (
    charId: string,
    patch: Partial<CharacterProfile>,
  ) => Promise<void>;
}) {
  const [binding, setBinding] = useState(false);
  const model = catalog?.models.find((item) => item.id === modelId);
  const error =
    catalog &&
    (!catalog.engine_ready
      ? catalog.engine_error || "检测环境未就绪，仍可手动剪辑。"
      : modelId && !model?.available
        ? model?.unavailable_reason || "模型不可用，请重新选择。"
        : !catalog.devices.find((d) => d.id === device)?.available
          ? "请改用可用的运行设备。"
          : "");
  return (
    <section className="model-select">
      <div className="section-head">
        <h3>
          <MicVocal size={17} />
          本场检测模型
        </h3>
        <a
          className="model-help"
          href="/help/faq#models"
          target="_blank"
          rel="noreferrer"
          aria-label="模型帮助"
          title="模型决定要找谁的歌声，点击查看训练与使用说明"
        >
          <CircleHelp size={16} />
        </a>
      </div>
      {!onDetect && (
        <p className="hint">
          选好要找的主播，导入后就能检测演唱。也可以跳过这一步，直接手动剪辑。
        </p>
      )}
      {character && (
        <div className="model-character-box">
          <div className="row-between">
            <span>
              <UserRound
                size={13}
                style={{ verticalAlign: "-2px", marginRight: 4 }}
              />
              当前人物：<strong>{characterDisplayLabel(character)}</strong>
            </span>
            {character.detector_model_id === (modelId || null) && modelId ? (
              <span style={{ color: "var(--success)", fontWeight: 600 }}>
                <Check
                  size={13}
                  style={{ verticalAlign: "-2px", marginRight: 2 }}
                />
                已绑定默认模型
              </span>
            ) : null}
          </div>
          <small>
            人物默认模型：
            {catalog?.models.find(
              (item) => item.id === character.detector_model_id,
            )?.name ||
              character.detector_model_id ||
              "未设置"}
          </small>
          {onBindCharacterModel && (
            <div className="row-between">
              <label
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 6,
                  cursor: disabled || binding ? "default" : "pointer",
                }}
              >
                <input
                  type="checkbox"
                  checked={Boolean(
                    character.auto_detect && character.detector_model_id,
                  )}
                  disabled={disabled || binding || !character.detector_model_id}
                  onChange={async (e) => {
                    setBinding(true);
                    try {
                      await onBindCharacterModel(character.id, {
                        auto_detect: e.target.checked,
                      });
                    } finally {
                      setBinding(false);
                    }
                  }}
                />
                下播自动检测切歌
              </label>
              {character.detector_model_id !== (modelId || null) && (
                <button
                  type="button"
                  className="text-action"
                  disabled={disabled || binding}
                  onClick={async () => {
                    setBinding(true);
                    try {
                      await onBindCharacterModel(
                        character.id,
                        modelId
                          ? { detector_model_id: modelId }
                          : { detector_model_id: null, auto_detect: false },
                      );
                    } finally {
                      setBinding(false);
                    }
                  }}
                >
                  {binding
                    ? "绑定中…"
                    : modelId
                      ? `设为「${character.name}」默认模型`
                      : `解绑「${character.name}」默认模型`}
                </button>
              )}
            </div>
          )}
        </div>
      )}
      <select
        disabled={disabled || !catalog}
        aria-label="选择主播模型"
        value={modelId || ""}
        onChange={(e) => onModel(e.target.value || null)}
      >
        <option value="">
          {!catalog ? "读取模型中…" : "选择对应主播的模型"}
        </option>
        {modelId && !model && <option value={modelId}>已选模型不可用</option>}
        {catalog?.models.map((m) => (
          <option key={m.id} value={m.id} disabled={!m.available}>
            {m.name}
            {!m.available ? "（不可用）" : ""}
          </option>
        ))}
      </select>
      <label className="model-device">
        运行设备
        <select
          disabled={disabled || !catalog}
          value={device}
          onChange={(e) => onDevice(e.target.value as DetectorDevice)}
        >
          {!catalog?.devices.length && <option value="auto">自动</option>}
          {catalog?.devices.map((d) => (
            <option value={d.id} key={d.id} disabled={!d.available}>
              {d.label}
            </option>
          ))}
        </select>
      </label>
      {error && <p className="voice-model-error">{error}</p>}
      {model && (
        <details className="voice-model-details">
          <summary>
            {model.origin === "trained"
              ? "我的训练模型"
              : model.origin === "imported"
                ? "导入的模型"
                : "预置模型，仅适用于对应主播"}
          </summary>
          <p>
            {model.architecture.toUpperCase()} ·{" "}
            {(model.size_bytes / 1048576).toFixed(1)} MB
          </p>
          <code title={model.sha256}>{model.sha256.slice(0, 16)}…</code>
        </details>
      )}
      {onDetect && (
        <button
          className="primary full"
          disabled={disabled || !model?.available || !!error}
          onClick={onDetect}
        >
          <AudioLines size={17} />
          检测演唱
        </button>
      )}
      <div className="model-links">
        <button className="text-action" onClick={onTrain}>
          <MicVocal size={14} />
          训练模型
        </button>
        <button className="text-action" onClick={onImport}>
          <Import size={14} />
          导入模型
        </button>
      </div>
    </section>
  );
}

export function ModelManager({
  catalog,
  onImported,
  onUse,
}: {
  catalog: ModelCatalog | null;
  onImported: (model: ModelInfo) => Promise<void> | void;
  onUse: (model: ModelInfo) => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const input = useRef<HTMLInputElement>(null);
  async function importModel() {
    if (!file) return;
    setBusy(true);
    setMessage("");
    setError("");
    try {
      const model = await api.uploadModel(file, name.trim());
      await onImported(model);
      setFile(null);
      setName("");
      if (input.current) input.current.value = "";
      setMessage(`“${model.name}”已通过格式校验，可以用于切歌。`);
    } catch (reason) {
      setError(
        reason instanceof Error ? reason.message : "导入失败，请检查模型文件",
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <section
      className="panel voice-library"
      aria-label="模型管理"
      id="model-library"
      tabIndex={-1}
    >
      <div className="voice-library-header">
        <div>
          <h2>我的模型</h2>
          <p>训练完成的模型会出现在这里，也可以导入已有模型。</p>
        </div>
        <a href="/help/faq#models" target="_blank" rel="noreferrer">
          模型使用帮助 ↗
        </a>
      </div>
      <div className="voice-import-form">
        <label className="field">
          已有模型文件
          <input
            ref={input}
            type="file"
            accept=".pt,.pth"
            disabled={busy}
            onChange={(event) => {
              setFile(event.target.files?.[0] || null);
              setError("");
              setMessage("");
            }}
          />
        </label>
        <label className="field">
          模型名称（选填）
          <input
            value={name}
            maxLength={100}
            disabled={busy}
            placeholder="例如：小歌 · 第一版"
            onChange={(event) => setName(event.target.value)}
          />
        </label>
        <button
          type="button"
          className="button"
          disabled={busy || !file}
          onClick={() => void importModel()}
        >
          {busy ? "正在导入并校验…" : "导入已有模型"}
        </button>
      </div>
      <p className="voice-note">支持 AutoSlicer .pt / .pth 检测模型。</p>
      {message && (
        <p className="voice-model-success" role="status">
          {message}
        </p>
      )}
      {error && (
        <p className="voice-model-error" role="alert">
          {error}
        </p>
      )}
      {!catalog ? (
        <p className="voice-note">正在读取模型库…</p>
      ) : catalog.models.length === 0 ? (
        <p className="voice-library-empty">
          还没有模型。完成上面的训练，或导入已有模型。
        </p>
      ) : (
        <div className="voice-model-list">
          {catalog.models.map((model) => (
            <article className="voice-model-card" key={model.id}>
              <div>
                <h3>{model.name}</h3>
                <p>
                  {model.origin === "trained"
                    ? "自行训练"
                    : model.origin === "preconfigured"
                      ? "预置参考模型"
                      : "已导入"}{" "}
                  · {(model.size_bytes / 1048576).toFixed(1)} MB
                </p>
                <details>
                  <summary>查看模型信息</summary>
                  <p>
                    {model.architecture.toUpperCase()} ·{" "}
                    {model.classes === 1
                      ? "目标演唱检测"
                      : `${model.classes} 类声音检测`}
                  </p>
                  <code>{model.sha256}</code>
                </details>
                {!model.available && (
                  <p className="voice-model-error">
                    {model.unavailable_reason}
                  </p>
                )}
              </div>
              <div className="voice-model-actions">
                <button
                  className="button primary"
                  type="button"
                  disabled={busy || !model.available}
                  onClick={() => onUse(model)}
                >
                  用此模型去切歌
                </button>
                {model.available && (
                  <a
                    href={`/api/models/${encodeURIComponent(model.id)}/download`}
                  >
                    导出模型
                  </a>
                )}
              </div>
            </article>
          ))}
        </div>
      )}
    </section>
  );
}
