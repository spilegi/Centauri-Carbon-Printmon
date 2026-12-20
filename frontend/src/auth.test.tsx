import { describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { AuthProvider, RequireAuth } from './auth';
import { ApiError } from './api';
import type { MeResponse } from './types';

vi.mock('./api', () => {
  class MockApiError extends Error {
    constructor(
      public status: number,
      message: string,
    ) {
      super(message);
      this.name = 'ApiError';
    }
  }
  return {
    ApiError: MockApiError,
    UNAUTHORIZED_EVENT: 'pg:unauthorized',
    api: {
      me: vi.fn<() => Promise<MeResponse>>(),
      login: vi.fn(),
      logout: vi.fn(),
    },
  };
});

import { api } from './api';

const meMock = vi.mocked(api.me);

function renderApp() {
  return render(
    <MemoryRouter initialEntries={['/secret']}>
      <AuthProvider>
        <Routes>
          <Route path="/login" element={<div>LOGIN PAGE</div>} />
          <Route
            path="/secret"
            element={
              <RequireAuth>
                <div>DASHBOARD</div>
              </RequireAuth>
            }
          />
        </Routes>
      </AuthProvider>
    </MemoryRouter>,
  );
}

describe('auth flow', () => {
  it('renders protected content when a session exists', async () => {
    meMock.mockResolvedValue({ username: 'admin' });
    renderApp();
    expect(await screen.findByText('DASHBOARD')).toBeInTheDocument();
    expect(screen.queryByText('LOGIN PAGE')).not.toBeInTheDocument();
  });

  it('redirects to /login when the session check returns 401', async () => {
    meMock.mockRejectedValue(new ApiError(401, 'Unauthorized'));
    renderApp();
    expect(await screen.findByText('LOGIN PAGE')).toBeInTheDocument();
    expect(screen.queryByText('DASHBOARD')).not.toBeInTheDocument();
  });

  it('redirects to /login when the session check hits a network error', async () => {
    meMock.mockRejectedValue(new ApiError(0, 'Network error'));
    renderApp();
    expect(await screen.findByText('LOGIN PAGE')).toBeInTheDocument();
  });

  it('logs out globally when a 401 happens later', async () => {
    meMock.mockResolvedValue({ username: 'admin' });
    renderApp();
    await screen.findByText('DASHBOARD');
    window.dispatchEvent(new Event('pg:unauthorized'));
    await waitFor(() => {
      expect(screen.getByText('LOGIN PAGE')).toBeInTheDocument();
    });
  });
});
