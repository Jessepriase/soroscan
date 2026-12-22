import { render, screen } from '@testing-library/react';
import AuthGuard from '../AuthGuard';

const mockPush = jest.fn();
let mockPathname = '/dashboard';

jest.mock('next/navigation', () => ({
  useRouter: () => ({
    push: mockPush,
    replace: jest.fn(),
    prefetch: jest.fn(),
    back: jest.fn(),
    forward: jest.fn(),
    refresh: jest.fn(),
  }),
  usePathname: () => mockPathname,
}));

const mockIsLoggedIn = jest.fn();

jest.mock('@/lib/auth', () => ({
  isLoggedIn: (...args: unknown[]) => mockIsLoggedIn(...args),
}));

describe('AuthGuard', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockPathname = '/dashboard';
  });

  it('shows the AUTHORIZING_SESSION status screen and never renders children when logged out', () => {
    mockIsLoggedIn.mockReturnValue(false);

    render(
      <AuthGuard>
        <div data-testid="protected-content">Protected Content</div>
      </AuthGuard>
    );

    const status = screen.getByRole('status');
    expect(status).toBeInTheDocument();
    expect(status).toHaveTextContent('AUTHORIZING_SESSION');
    expect(screen.queryByTestId('protected-content')).not.toBeInTheDocument();
  });

  it('redirects a logged-out user to /login with the encoded callbackUrl', () => {
    mockIsLoggedIn.mockReturnValue(false);
    mockPathname = '/dashboard';

    render(
      <AuthGuard>
        <div data-testid="protected-content">Protected Content</div>
      </AuthGuard>
    );

    expect(mockPush).toHaveBeenCalledTimes(1);
    expect(mockPush).toHaveBeenCalledWith(
      `/login?callbackUrl=${encodeURIComponent('/dashboard')}`
    );
  });

  it('renders children and does not redirect when logged in', () => {
    mockIsLoggedIn.mockReturnValue(true);

    render(
      <AuthGuard>
        <div data-testid="protected-content">Protected Content</div>
      </AuthGuard>
    );

    expect(screen.getByTestId('protected-content')).toBeInTheDocument();
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    expect(mockPush).not.toHaveBeenCalled();
  });

  it('correctly encodes the callbackUrl for a pathname with special characters', () => {
    mockIsLoggedIn.mockReturnValue(false);
    const specialPath = '/dashboard/accounts/GABC...123?tab=tx&sort=desc#top';
    mockPathname = specialPath;

    render(
      <AuthGuard>
        <div data-testid="protected-content">Protected Content</div>
      </AuthGuard>
    );

    expect(mockPush).toHaveBeenCalledTimes(1);
    expect(mockPush).toHaveBeenCalledWith(
      `/login?callbackUrl=${encodeURIComponent(specialPath)}`
    );
    expect(mockPush.mock.calls[0][0]).toContain(
      'callbackUrl=%2Fdashboard%2Faccounts%2FGABC...123%3Ftab%3Dtx%26sort%3Ddesc%23top'
    );
  });
});