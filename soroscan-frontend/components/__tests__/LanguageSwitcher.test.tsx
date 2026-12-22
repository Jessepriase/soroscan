import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import LanguageSwitcher from '../LanguageSwitcher';

const mockPush = jest.fn();
const mockUsePathname = jest.fn();
const mockUseLocale = jest.fn();

jest.mock('next/navigation', () => ({
  useRouter: () => ({ push: mockPush }),
  usePathname: () => mockUsePathname(),
}));

jest.mock('next-intl', () => ({
  useLocale: () => mockUseLocale(),
}));

jest.mock('@/i18n', () => ({
  locales: ['en', 'es'],
}));

describe('LanguageSwitcher', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockUseLocale.mockReturnValue('en');
    mockUsePathname.mockReturnValue('/en/settings');
  });

  it('shows the current locale in the select', () => {
    render(<LanguageSwitcher />);

    const select = screen.getByRole('combobox');
    expect(select).toHaveValue('en');
  });

  it('replaces the locale segment when choosing another locale', async () => {
    render(<LanguageSwitcher />);

    const select = screen.getByRole('combobox');
    fireEvent.change(select, { target: { value: 'es' } });

    await waitFor(() => {
      expect(mockPush).toHaveBeenCalledWith('/es/settings');
    });
  });

  it('inserts a locale segment when the path has none', async () => {
    mockUsePathname.mockReturnValue('/settings');

    render(<LanguageSwitcher />);

    const select = screen.getByRole('combobox');
    fireEvent.change(select, { target: { value: 'es' } });

    await waitFor(() => {
      expect(mockPush).toHaveBeenCalledWith('/es/settings');
    });
  });

  it('disables the select while the transition is pending', async () => {
    render(<LanguageSwitcher />);

    const select = screen.getByRole('combobox');
    expect(select).not.toBeDisabled();

    fireEvent.change(select, { target: { value: 'es' } });

    await waitFor(() => {
      expect(select).toBeDisabled();
    });
  });
});