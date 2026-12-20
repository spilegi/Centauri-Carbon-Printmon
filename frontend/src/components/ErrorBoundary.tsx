import { Component } from 'react';
import type { ErrorInfo, ReactNode } from 'react';

interface Props {
  children: ReactNode;
}

interface State {
  error: Error | null;
}

/**
 * Catches render errors anywhere below it and shows a recoverable error
 * screen instead of blanking the whole page.
 */
export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    // Keep a console trail for debugging; the server log ring does not see
    // client-side crashes.
    console.error('PrintGuard UI crash:', error, info.componentStack);
  }

  render(): ReactNode {
    const { error } = this.state;
    if (!error) return this.props.children;
    return (
      <div className="page">
        <div className="card" style={{ maxWidth: 560, margin: '48px auto', padding: 24 }}>
          <h1 style={{ marginTop: 0 }}>Something went wrong</h1>
          <p className="muted">
            The interface hit an unexpected error. Your data is safe — try
            reloading. If this keeps happening, check the browser console.
          </p>
          <pre
            className="small"
            style={{
              whiteSpace: 'pre-wrap',
              background: 'rgba(127,127,127,0.1)',
              padding: 8,
              borderRadius: 6,
            }}
          >
            {error.message}
          </pre>
          <div style={{ display: 'flex', gap: 8, marginTop: 16 }}>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => this.setState({ error: null })}
            >
              Try again
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => window.location.reload()}
            >
              Reload page
            </button>
          </div>
        </div>
      </div>
    );
  }
}