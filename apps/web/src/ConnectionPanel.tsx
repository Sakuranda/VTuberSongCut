import { useState } from "react";
import type { FormEvent } from "react";
import { ArrowUpRight, ChevronDown, Plug, RefreshCw } from "lucide-react";
import { api } from "./api";
import type { Connections } from "./api";
import { deviceLink } from "./recordings";
import { usePolling } from "./usePolling";

export function ConnectionPanel({ onChange }: { onChange: () => void }) {
  const [data, setData] = useState<Connections>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [readError, setReadError] = useState("");
  const [authCode, setAuthCode] = useState("");
  const [proxyInput, setProxyInput] = useState<string | null>(null);
  const [count, setCount] = useState(0);
  const codex = data?.codex,
    antigravity = data?.antigravity,
    biliup = data?.biliup;
  const url = deviceLink(codex?.url ?? "", "codex");
  const agyUrl = deviceLink(antigravity?.url ?? "", "antigravity");
  usePolling(
    async (signal) => {
      try {
        const next = await api.connections(signal);
        if (signal.aborted) return;
        const wasPending = Boolean(codex?.pending || antigravity?.pending);
        const nowPending = Boolean(
          next.codex.pending || next.antigravity?.pending,
        );
        if (wasPending && !nowPending) onChange();
        setData(next);
        setReadError("");
        return nowPending;
      } catch (err) {
        if (!signal.aborted)
          setReadError(
            err instanceof Error ? err.message : "无法读取连接状态。",
          );
        return Boolean(codex?.pending || antigravity?.pending);
      }
    },
    !busy,
    3000,
    String(count),
  );
  async function connect(service: string, work: () => Promise<Connections>) {
    if (busy) return;
    setBusy(service);
    setError("");
    try {
      setData(await work());
      onChange();
    } catch (err) {
      setError(err instanceof Error ? err.message : "连接失败，请重试。");
      setCount((k) => k + 1);
    } finally {
      setBusy("");
    }
  }
  function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    event.currentTarget.reset();
    void connect("biliup", () =>
      api.biliupLogin(
        String(values.get("username")).trim(),
        String(values.get("password")),
      ),
    );
  }
  function submitAntigravity(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const code = authCode.trim();
    if (!code) return;
    setAuthCode("");
    void connect("agy-submit", () => api.antigravitySubmit(code));
  }
  function submitProxy(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const nextProxy = (proxyInput ?? data?.proxy ?? "").trim();
    void connect("proxy", async () => {
      const updated = await api.saveAiProxy(nextProxy);
      setProxyInput(null);
      return updated;
    });
  }
  return (
    <details className="panel nas-connections">
      <summary>
        <strong>
          <Plug size={17} />
          账号连接
        </strong>
        <span className="connection" data-online={codex?.connected}>
          Codex{" "}
          {codex?.connected
            ? "已登录"
            : codex?.pending
              ? "等待授权"
              : data
                ? "未登录"
                : "…"}
        </span>
        <span className="connection" data-online={antigravity?.connected}>
          Antigravity{" "}
          {antigravity?.connected
            ? "已登录"
            : antigravity?.pending
              ? "等待授权"
              : data
                ? "未登录"
                : "…"}
        </span>
        <span className="connection" data-online={biliup?.connected}>
          biliup {biliup?.connected ? "已连接" : data ? "未连接" : "…"}
        </span>
        <ChevronDown size={16} />
      </summary>
      <div className="connection-grid">
        <section>
          <h3>Codex · 生成封面</h3>
          <p className="hint">
            {codex?.message || "使用设备码完成登录，授权会保存在当前服务器。"}
          </p>
          {codex?.pending ? (
            <>
              {url && codex.code ? (
                <div className="device-link">
                  <a href={url} target="_blank" rel="noopener noreferrer">
                    打开 OpenAI 授权页
                    <ArrowUpRight size={15} />
                  </a>
                  <code>{codex.code}</code>
                </div>
              ) : (
                <p className="hint">正在等待有效的 OpenAI 授权地址与设备码。</p>
              )}
              <button
                disabled={!!busy}
                onClick={() =>
                  void connect("cancel", () => api.codexLogin("cancel"))
                }
              >
                取消登录
              </button>
            </>
          ) : (
            <button
              disabled={!!busy || !codex?.installed || codex.connected}
              onClick={() =>
                void connect("start", () => api.codexLogin("start"))
              }
            >
              {busy === "start"
                ? "请求设备码…"
                : codex?.connected
                  ? "已登录 Codex"
                  : "登录 Codex"}
            </button>
          )}
        </section>
        <section>
          <h3>Antigravity · 生成封面</h3>
          <p className="hint">
            {antigravity?.message ||
              "通过 Google 账号无浏览器授权绑定 Gemini Antigravity，用于生成封面。"}
          </p>
          {antigravity?.pending ? (
            <>
              {agyUrl ? (
                <div className="device-link">
                  <a href={agyUrl} target="_blank" rel="noopener noreferrer">
                    打开 Google 授权页
                    <ArrowUpRight size={15} />
                  </a>
                </div>
              ) : (
                <p className="hint">正在生成 Google 授权链接…</p>
              )}
              <form className="agy-auth-form" onSubmit={submitAntigravity}>
                <label className="field">
                  授权码或回调网址
                  <input
                    name="code"
                    value={authCode}
                    onChange={(e) => setAuthCode(e.target.value)}
                    placeholder="粘贴页面授权码或完整回调链接"
                    autoComplete="off"
                    required
                  />
                </label>
                <div className="nas-actions">
                  <button
                    className="primary"
                    disabled={!!busy || !authCode.trim()}
                  >
                    {busy === "agy-submit" ? "验证中…" : "完成绑定"}
                  </button>
                  <button
                    type="button"
                    disabled={!!busy}
                    onClick={() => {
                      setAuthCode("");
                      void connect("agy-cancel", () =>
                        api.antigravityLogin("cancel"),
                      );
                    }}
                  >
                    取消登录
                  </button>
                </div>
              </form>
            </>
          ) : antigravity?.connected ? (
            <div className="nas-actions">
              <button disabled>已登录 Antigravity</button>
              <button
                type="button"
                className="text-action"
                disabled={!!busy}
                onClick={() =>
                  void connect("agy-logout", () =>
                    api.antigravityLogin("logout"),
                  )
                }
              >
                {busy === "agy-logout" ? "退出中…" : "切换账号"}
              </button>
            </div>
          ) : (
            <button
              disabled={!!busy || !antigravity?.installed}
              onClick={() => {
                setAuthCode("");
                void connect("agy-start", () => api.antigravityLogin("start"));
              }}
            >
              {busy === "agy-start" ? "请求授权链接…" : "登录 Antigravity"}
            </button>
          )}
        </section>
        <section>
          <h3>biliup · 投稿账号</h3>
          <p className="hint">
            {biliup?.message ||
              "使用 biliup 网页的登录信息。连接成功后服务器会保存配置，并读取已登录的 B 站账号。"}
          </p>
          <form onSubmit={login}>
            <label className="field">
              网页用户名
              <input name="username" autoComplete="username" required />
            </label>
            <label className="field">
              网页密码
              <input
                name="password"
                type="password"
                autoComplete="current-password"
                required
              />
            </label>
            <button disabled={!!busy}>
              {busy === "biliup"
                ? "连接中…"
                : biliup?.configured
                  ? "更新连接"
                  : "连接 biliup"}
            </button>
          </form>
          <p className="hint">
            先在 biliup 添加 B 站账号，再返回这里检查连接，刷新可选的投稿账号。
          </p>
          {biliup?.manage_url &&
            /^https?:\/\//i.test(biliup.manage_url) &&
            (biliup.gateway_port ?? 1) > 0 && (
              <a
                className="biliup-link"
                href={biliup.manage_url}
                target="_blank"
                rel="noopener noreferrer"
              >
                去 biliup 登录 B 站账号
                <ArrowUpRight size={15} />
              </a>
            )}
        </section>
      </div>
      <form className="connection-proxy" onSubmit={submitProxy}>
        <label className="field">
          AI 服务代理（可选，仅用于 Antigravity / Codex 访问海外接口，不影响
          biliup 录播与 B 站投稿）
          <input
            name="proxy"
            value={proxyInput ?? data?.proxy ?? ""}
            onChange={(e) => setProxyInput(e.target.value)}
            placeholder="例如 http://192.168.31.133:7890 或 socks5://192.168.31.133:7890（留空直连）"
            autoComplete="off"
          />
        </label>
        <div className="nas-actions">
          <button disabled={!!busy}>
            {busy === "proxy" ? "保存中…" : "保存代理"}
          </button>
          {(proxyInput ?? data?.proxy) && (
            <button
              type="button"
              disabled={!!busy}
              onClick={() =>
                void connect("proxy", async () => {
                  const updated = await api.saveAiProxy("");
                  setProxyInput(null);
                  return updated;
                })
              }
            >
              清空直连
            </button>
          )}
        </div>
      </form>
      <div className="connection-footer">
        <span className="publish-error" role="alert">
          {error || readError}
        </span>
        <button
          className="text-action"
          disabled={!!busy}
          onClick={() => {
            setError("");
            setCount((k) => k + 1);
            onChange();
          }}
        >
          <RefreshCw size={14} />
          检查连接
        </button>
      </div>
    </details>
  );
}
