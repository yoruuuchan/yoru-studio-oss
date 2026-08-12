import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { ApiError, fetchLoginCsrf, fetchMe, login } from './api';
import type { MeResponse } from './api';
import ThemeToggle from './ThemeToggle';

interface Props {
  onLoggedIn: (me: MeResponse) => void;
}

function LoginPage({ onLoggedIn }: Props) {
  const [password, setPassword] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [warmupError, setWarmupError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchLoginCsrf().catch((err: unknown) => {
      if (cancelled) return;
      const message = err instanceof Error ? err.message : String(err);
      setWarmupError(message);
    });
    return () => {
      cancelled = true;
    };
  }, []);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      await login(password);
      const me = await fetchMe();
      if (!me) throw new Error('会话建立失败，请重试');
      onLoggedIn(me);
    } catch (err) {
      setError(describeLoginError(err));
      setSubmitting(false);
    }
  }

  return (
    <div className="page-center">
      <div className="page-corner">
        <ThemeToggle />
      </div>
      <form className="card" onSubmit={onSubmit}>
        <div className="brand-block">
          <span className="brand-mark" aria-hidden="true" />
          <h1 className="brand">yoru·studio</h1>
          <p className="brand-sub">创作执行台</p>
        </div>
        <p className="muted small">用你的密码登入</p>
        <label className="field">
          <span className="field-label">密码</span>
          <input
            type="password"
            className="input"
            autoFocus
            autoComplete="current-password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            disabled={submitting}
          />
        </label>
        {error && <p className="error">{error}</p>}
        {!error && warmupError && (
          <p className="error">初始化失败：{warmupError}。仍可尝试登录。</p>
        )}
        <button
          type="submit"
          className="btn"
          disabled={submitting || password.length === 0}
        >
          {submitting ? '登入中…' : '登入'}
        </button>
      </form>
      <p className="muted small">
        <a
          href="https://github.com/yoruuuchan/yoru-studio-oss"
          target="_blank"
          rel="noopener noreferrer"
        >
          source · AGPL-3.0-only
        </a>
      </p>
    </div>
  );
}

function describeLoginError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 0) return '网络或服务异常，检查后端服务是否在跑';
    if (err.status === 401) return '密码不对，再试一次';
    if (err.status === 403) return '会话校验失败，请刷新页面再试';
    if (err.status === 429) return '尝试次数太多，请稍后再来';
    const suffix = err.detail ? `：${err.detail}` : '';
    return `服务异常（${err.status}）${suffix}`;
  }
  if (err instanceof Error) return err.message;
  return String(err);
}

export default LoginPage;
