import { useEffect, useState } from "react";
import { Headphones, Search, X } from "lucide-react";
import { api } from "./api";
import type { Project, Suggestions } from "./api";
import { formatTimecode } from "./editing";

type Props = {
  project: Project;
  disabled: boolean;
  canPlay: boolean;
  onListen: (start: number, end: number) => void;
  onAdd: (start: number, end: number) => void;
};

const stamp = (ms: number) => formatTimecode(ms).slice(0, -4);

export function ReviewGaps({ project, disabled, canPlay, onListen, onAdd }: Props) {
  const [open, setOpen] = useState(false);
  const [result, setResult] = useState<Suggestions | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    const { signal } = controller;
    api.suggestions(project.id, signal).then(
      (value) => { if (!signal.aborted) setResult(value); },
      (e) => {
        if (!signal.aborted)
          setError(e instanceof Error ? e.message : "查漏失败，请稍后重试。");
      },
    );
    return () => controller.abort();
  }, [open, project.id]);

  const items = result?.items.filter((item) =>
    !project.clips.some((c) => c.start_ms < item.end_ms && c.end_ms > item.start_ms),
  ) ?? [];
  return (
    <div className="gap-review">
      <button
        className="text-action"
        disabled={!open && disabled}
        aria-expanded={open}
        title={disabled && !open ? "等任务结束并保存修改后即可查漏" : "检查上次检测中可能遗漏的演唱"}
        onClick={() => {
          setResult(null);
          setError("");
          setOpen(!open);
        }}
      >
        {open ? <X size={14} /> : <Search size={14} />}
        {open ? "收起查漏" : "查漏"}
      </button>
      {open && (
        <section aria-label="查漏结果">
          <p role="status">
            {error || (!result ? "正在检查未选中的时段…" :
              result.items.length && !items.length ? "这些时段已在片段中。" : result.message)}
          </p>
          {items.map(({ start_ms: a, end_ms: b, listen_ms }) => (
            <div key={a}>
              <code>{stamp(a)} – {stamp(b)}</code>
              <div>
                <button
                  disabled={!canPlay}
                  onClick={() => onListen(listen_ms, Math.min(b, listen_ms + 10000))}
                  aria-label={`试听 ${stamp(listen_ms)} 开始的 10 秒`}
                >
                  <Headphones size={14} />试听 10 秒
                </button>
                <button disabled={disabled} aria-label={`添加 ${stamp(a)} 开始的片段`}
                  onClick={() => onAdd(a, b)}>添加</button>
              </div>
            </div>
          ))}
        </section>
      )}
    </div>
  );
}
