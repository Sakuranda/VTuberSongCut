import { useState } from "react";
import { api, type Project, type Evidence } from "./api";
import { Modal } from "./Output";
export function CharacterBackfillPanel({
  projects,
  refresh,
}: {
  projects: Project[];
  refresh: () => void;
}) {
  const [items, setItems] = useState<Evidence[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  async function check(apply = false) {
    setBusy(true);
    setNotice("");
    setItems([]);
    try {
      if (apply) {
        const result = await api.applyAssignments(
          (items ?? []).flatMap((item) =>
            item.status === "matched" &&
            item.character_id &&
            selected.includes(item.project_id)
              ? [
                  {
                    character_id: item.character_id,
                    project_id: item.project_id,
                  },
                ]
              : [],
          ),
        );
        setNotice(`已更新 ${result.projects} 个项目、${result.drafts} 条草稿`);
        refresh();
      }
      const preview = await api.previewAssignments();
      setItems(preview.items);
      setSelected(
        preview.items
          .filter((item) => item.status === "matched")
          .map((item) => item.project_id),
      );
    } catch (err) {
      setNotice(String(err));
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <button onClick={() => check()}>历史归属一键检查</button>
      {items && (
        <Modal
          title={`历史归属 · ${items.reduce((sum, item) => sum + item.unassigned_drafts, 0)} 条未绑定草稿`}
          onClose={() => {
            if (!busy) setItems(null);
          }}
        >
          <div className="dialog-body">
            <p>
              按项目核对已绑定人物、草稿与文件名前缀。仅勾选唯一匹配；已提交或忙碌的草稿不改动。
            </p>
            <p role="status">{busy ? "正在处理…" : notice}</p>
            {items.map((item) => (
              <label key={item.project_id} className="song-line">
                <input
                  type="checkbox"
                  disabled={busy || item.status !== "matched"}
                  checked={selected.includes(item.project_id)}
                  onChange={(event) =>
                    setSelected(
                      event.target.checked
                        ? [...selected, item.project_id]
                        : selected.filter((id) => id !== item.project_id),
                    )
                  }
                />
                <strong>
                  {projects.find((project) => project.id === item.project_id)
                    ?.source_name || item.project_id}
                </strong>
                {item.status === "conflict" ? "冲突：" : ""}
                {item.evidence.join(" / ") || "无证据"} ·{" "}
                {item.unassigned_drafts} 条
              </label>
            ))}
          </div>
          <footer>
            <button
              className="primary"
              disabled={busy || !items.length || !selected.length}
              onClick={() => check(true)}
            >
              确认所选 {selected.length} 个项目的归属
            </button>
          </footer>
        </Modal>
      )}
    </>
  );
}
