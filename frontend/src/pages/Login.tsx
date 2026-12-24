import { useState } from 'react';
import type { FormEvent } from 'react';
import { Navigate, useLocation, useNavigate } from 'react-router-dom';
import { useAuth } from '../auth';
import { ApiError } from '../api';
import { Button } from '../components/Button';
import { FormField } from '../components/FormField';

export function LoginPage() {
  const { username, loading, login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [user, setUser] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (!loading && username) {
    const from = (location.state as { from?: string } | null)?.from;
    return <Navigate to={from && from !== '/login' ? from : '/'} replace />;
  }

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      await login(user.trim(), password);
      const from = (location.state as { from?: string } | null)?.from;
      navigate(from && from !== '/login' ? from : '/', { replace: true });
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Login failed');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="page-center login-page">
      <form className="card login-card" onSubmit={onSubmit}>
        <div className="card-body">
          <div className="login-brand">
            <span className="brand-mark" aria-hidden="true">
              ◈
            </span>
            <h1>PrintGuard</h1>
          </div>
          <p className="muted small login-sub">Sign in to monitor your printers</p>
          <FormField label="Username" htmlFor="login-username" required>
            <input
              id="login-username"
              name="username"
              type="text"
              autoComplete="username"
              value={user}
              onChange={(e) => setUser(e.target.value)}
              required
            />
          </FormField>
          <FormField label="Password" htmlFor="login-password" required>
            <input
              id="login-password"
              name="password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
          </FormField>
          {error && (
            <div className="form-error" role="alert">
              {error}
            </div>
          )}
          <Button variant="primary" loading={busy} type="submit" title="Sign in">
            Sign in
          </Button>
        </div>
      </form>
    </div>
  );
}
