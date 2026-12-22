import React from 'react';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import '@testing-library/jest-dom';

// Mock the export/import API module. The component is expected to import these
// helpers from a sibling api module; adjust the path below if the component
// imports them from a different location.
jest.mock('./api', () => ({
  exportOrgSettings: jest.fn(),
  importOrgSettings: jest.fn(),
}));

import { exportOrgSettings, importOrgSettings } from './api';
import OrgSettingsExportImport from './OrgSettingsExportImport';

const mockedExport = exportOrgSettings as jest.Mock;
const mockedImport = importOrgSettings as jest.Mock;

const validSettings = {
  organization: { name: 'Acme', slug: 'acme' },
  members: [],
  apiKeys: [],
};

const makeFile = (content: string, name = 'settings.json', type = 'application/json') =>
  new File([content], name, { type });

describe('OrgSettingsExportImport', () => {
  let createObjectURLSpy: jest.SpyInstance;
  let revokeObjectURLSpy: jest.SpyInstance;
  let clickSpy: jest.SpyInstance;

  beforeEach(() => {
    jest.clearAllMocks();

    // URL.createObjectURL / revokeObjectURL are not implemented in jsdom.
    createObjectURLSpy = jest
      .spyOn(URL, 'createObjectURL')
      .mockReturnValue('blob:mock-url');
    revokeObjectURLSpy = jest
      .spyOn(URL, 'revokeObjectURL')
      .mockImplementation(() => {});

    // Prevent jsdom from attempting a real navigation on anchor click.
    clickSpy = jest
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(() => {});

    mockedExport.mockResolvedValue({
      data: JSON.stringify(validSettings),
      filename: 'org-settings.json',
    });
    mockedImport.mockResolvedValue({ success: true });
  });

  afterEach(() => {
    createObjectURLSpy.mockRestore();
    revokeObjectURLSpy.mockRestore();
    clickSpy.mockRestore();
  });

  describe('export', () => {
    it('requests export without API keys by default and triggers a download', async () => {
      render(<OrgSettingsExportImport />);

      const exportButton = screen.getByRole('button', { name: /export/i });
      fireEvent.click(exportButton);

      await waitFor(() => {
        expect(mockedExport).toHaveBeenCalledTimes(1);
      });

      // Default: API keys excluded.
      expect(mockedExport).toHaveBeenCalledWith(
        expect.objectContaining({ includeApiKeys: false })
      );

      expect(createObjectURLSpy).toHaveBeenCalledTimes(1);
      expect(clickSpy).toHaveBeenCalledTimes(1);

      // Done state is shown after a successful export.
      await waitFor(() => {
        expect(
          screen.getByText(/export (complete|done|successful)/i)
        ).toBeInTheDocument();
      });
    });

    it('includes API keys in the request when the checkbox is checked', async () => {
      render(<OrgSettingsExportImport />);

      const includeKeysCheckbox = screen.getByLabelText(/include api keys/i);
      fireEvent.click(includeKeysCheckbox);
      expect(includeKeysCheckbox).toBeChecked();

      fireEvent.click(screen.getByRole('button', { name: /export/i }));

      await waitFor(() => {
        expect(mockedExport).toHaveBeenCalledTimes(1);
      });

      expect(mockedExport).toHaveBeenCalledWith(
        expect.objectContaining({ includeApiKeys: true })
      );
    });

    it('shows an error state when export fails', async () => {
      mockedExport.mockRejectedValueOnce(new Error('boom'));

      render(<OrgSettingsExportImport />);
      fireEvent.click(screen.getByRole('button', { name: /export/i }));

      await waitFor(() => {
        expect(screen.getByText(/failed|error/i)).toBeInTheDocument();
      });
    });
  });

  describe('import', () => {
    it('moves to the confirm phase when a valid JSON file is chosen', async () => {
      render(<OrgSettingsExportImport />);

      const input = screen.getByLabelText(/choose.*file|import file/i) as HTMLInputElement;
      const file = makeFile(JSON.stringify(validSettings));

      await act(async () => {
        fireEvent.change(input, { target: { files: [file] } });
      });

      await waitFor(() => {
        expect(
          screen.getByRole('button', { name: /confirm import/i })
        ).toBeInTheDocument();
      });

      // The API must not be called until the user confirms.
      expect(mockedImport).not.toHaveBeenCalled();
    });

    it('moves to the confirm phase when a valid JSON file is dropped', async () => {
      render(<OrgSettingsExportImport />);

      const dropZone = screen.getByLabelText(/drop.*file|import file/i);
      const file = makeFile(JSON.stringify(validSettings));

      await act(async () => {
        fireEvent.drop(dropZone, {
          dataTransfer: { files: [file] },
        });
      });

      await waitFor(() => {
        expect(
          screen.getByRole('button', { name: /confirm import/i })
        ).toBeInTheDocument();
      });

      expect(mockedImport).not.toHaveBeenCalled();
    });

    it('shows the error state for invalid JSON and resets via "Dismiss error and try again"', async () => {
      render(<OrgSettingsExportImport />);

      const input = screen.getByLabelText(/choose.*file|import file/i) as HTMLInputElement;
      const badFile = makeFile('{ not valid json');

      await act(async () => {
        fireEvent.change(input, { target: { files: [badFile] } });
      });

      await waitFor(() => {
        expect(
          screen.getByRole('button', { name: /dismiss error and try again/i })
        ).toBeInTheDocument();
      });

      fireEvent.click(
        screen.getByRole('button', { name: /dismiss error and try again/i })
      );

      await waitFor(() => {
        expect(
          screen.queryByRole('button', { name: /dismiss error and try again/i })
        ).not.toBeInTheDocument();
      });

      // Back to the initial phase, no import attempted.
      expect(mockedImport).not.toHaveBeenCalled();
    });

    it('shows the error state for an oversized file', async () => {
      render(<OrgSettingsExportImport />);

      const input = screen.getByLabelText(/choose.*file|import file/i) as HTMLInputElement;
      // Build a file larger than any reasonable limit (e.g. > 1MB).
      const bigContent = 'x'.repeat(2 * 1024 * 1024);
      const bigFile = makeFile(bigContent);

      await act(async () => {
        fireEvent.change(input, { target: { files: [bigFile] } });
      });

      await waitFor(() => {
        expect(
          screen.getByRole('button', { name: /dismiss error and try again/i })
        ).toBeInTheDocument();
      });

      expect(mockedImport).not.toHaveBeenCalled();
    });

    it('cancels an import without calling the API', async () => {
      render(<OrgSettingsExportImport />);

      const input = screen.getByLabelText(/choose.*file|import file/i) as HTMLInputElement;
      const file = makeFile(JSON.stringify(validSettings));

      await act(async () => {
        fireEvent.change(input, { target: { files: [file] } });
      });

      await waitFor(() => {
        expect(
          screen.getByRole('button', { name: /confirm import/i })
        ).toBeInTheDocument();
      });

      fireEvent.click(screen.getByRole('button', { name: /cancel import/i }));

      await waitFor(() => {
        expect(
          screen.queryByRole('button', { name: /confirm import/i })
        ).not.toBeInTheDocument();
      });

      expect(mockedImport).not.toHaveBeenCalled();
    });

    it('confirms the import, sends the file contents, honours the API keys checkbox and shows success', async () => {
      render(<OrgSettingsExportImport />);

      const input = screen.getByLabelText(/choose.*file|import file/i) as HTMLInputElement;
      const file = makeFile(JSON.stringify(validSettings));

      await act(async () => {
        fireEvent.change(input, { target: { files: [file] } });
      });

      await waitFor(() => {
        expect(
          screen.getByRole('button', { name: /confirm import/i })
        ).toBeInTheDocument();
      });

      const alsoImportKeys = screen.getByLabelText(/also import api keys/i);
      fireEvent.click(alsoImportKeys);
      expect(alsoImportKeys).toBeChecked();

      fireEvent.click(screen.getByRole('button', { name: /confirm import/i }));

      await waitFor(() => {
        expect(mockedImport).toHaveBeenCalledTimes(1);
      });

      expect(mockedImport).toHaveBeenCalledWith(
        expect.objectContaining({
          includeApiKeys: true,
        })
      );

      // The file contents should be forwarded to the API.
      const callArg = mockedImport.mock.calls[0][0];
      const serialized = JSON.stringify(callArg);
      expect(serialized).toContain('Acme');

      await waitFor(() => {
        expect(
          screen.getByText(/import (complete|done|successful)/i)
        ).toBeInTheDocument();
      });
    });

    it('shows an error state when the import API call fails', async () => {
      mockedImport.mockRejectedValueOnce(new Error('server error'));

      render(<OrgSettingsExportImport />);

      const input = screen.getByLabelText(/choose.*file|import file/i) as HTMLInputElement;
      const file = makeFile(JSON.stringify(validSettings));

      await act(async () => {
        fireEvent.change(input, { target: { files: [file] } });
      });

      await waitFor(() => {
        expect(
          screen.getByRole('button', { name: /confirm import/i })
        ).toBeInTheDocument();
      });

      fireEvent.click(screen.getByRole('button', { name: /confirm import/i }));

      await waitFor(() => {
        expect(screen.getByText(/failed|error/i)).toBeInTheDocument();
      });
    });
  });
});