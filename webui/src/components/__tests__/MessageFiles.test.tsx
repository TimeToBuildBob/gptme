import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { toast } from 'sonner';
import { TooltipProvider } from '@/components/ui/tooltip';
import { saveBlob } from '@/utils/workspaceApi';
import { MessageFiles } from '../MessageFiles';

let authHeader: string | null;
const getClient = jest.fn(() => ({ baseUrl: 'http://owner:5700/', authHeader }));
jest.mock('@/contexts/ApiContext', () => ({ useApi: () => ({ getClient }) }));
jest.mock('@/utils/workspaceApi', () => ({ saveBlob: jest.fn() }));
jest.mock('sonner', () => ({ toast: { error: jest.fn() } }));

const FILES = 'http://owner:5700/api/v2/conversations/c%201/files/attachments';
const show = (file: string) =>
  render(
    <TooltipProvider>
      <MessageFiles files={[file]} conversationId="c 1" serverId="s2" />
    </TooltipProvider>
  );
const answer = (type: string) => {
  const blob = new Blob(['x'], { type });
  global.fetch = jest.fn().mockResolvedValue({ ok: true, blob: async () => blob });
  return blob;
};

beforeEach(() => {
  jest.clearAllMocks();
  authHeader = 'Bearer t';
  URL.createObjectURL = jest.fn(() => 'blob:made');
  URL.revokeObjectURL = jest.fn();
});

describe('MessageFiles', () => {
  it('downloads with the token of the server that owns the conversation', async () => {
    const blob = answer('text/csv');
    show('attachments/März 1.csv');
    // `fireEvent` returns false when the browser's own, token-less request was stopped.
    expect(fireEvent.click(screen.getByTitle('Download'))).toBe(false);
    await waitFor(() => expect(saveBlob).toHaveBeenCalledWith(blob, 'März 1.csv'));
    expect(getClient).toHaveBeenCalledWith('s2');
    expect(global.fetch).toHaveBeenCalledWith(
      `${FILES}/M%C3%A4rz%201.csv`,
      expect.objectContaining({ headers: { Authorization: 'Bearer t' } })
    );
  });

  it('leaves the link to the browser when the server needs no token', () => {
    authHeader = null;
    global.fetch = jest.fn();
    show('attachments/a.csv');
    const link = screen.getByTitle('Download');
    expect(link).toHaveAttribute('href', `${FILES}/a.csv`);
    expect(link).toHaveAttribute('download', 'a.csv');
    fireEvent.click(link);
    expect(global.fetch).not.toHaveBeenCalled();
  });

  it('says so when the file cannot be fetched', async () => {
    global.fetch = jest.fn().mockResolvedValue({ ok: false, status: 404 });
    show('attachments/a.csv');
    fireEvent.click(screen.getByTitle('Download'));
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith('Could not get a.csv', { description: 'HTTP 404' })
    );
    expect(saveBlob).not.toHaveBeenCalled();
  });

  it('shows an attached picture fetched with the token', async () => {
    answer('image/png');
    show('attachments/photo.png');
    await waitFor(() => expect(screen.getByRole('img')).toHaveAttribute('src', 'blob:made'));
    expect(global.fetch).toHaveBeenCalledWith(
      `${FILES}/photo.png`,
      expect.objectContaining({ headers: { Authorization: 'Bearer t' } })
    );
  });

  it('says so when a picture cannot be loaded', async () => {
    global.fetch = jest.fn().mockResolvedValue({ ok: false, status: 401 });
    show('attachments/photo.png');
    expect(await screen.findByText(/Failed to load image/)).toBeInTheDocument();
  });

  // A blob URL has this page's origin: a page or an SVG would run its script here.
  it.each([
    ['application/pdf', 'application/pdf'],
    ['text/html; charset=utf-8', 'text/plain;charset=utf-8'],
    ['image/svg+xml', null],
    ['text/html, application/pdf', null],
    ['application/zip', null],
  ])('opens %s in a tab as %s', async (type, shown) => {
    const blob = answer(type);
    const tab = { opener: window, location: { href: '' }, close: jest.fn() };
    window.open = jest.fn(() => tab as unknown as Window);
    show('attachments/a.bin');
    fireEvent.click(screen.getByTitle('Open in new tab'));
    if (shown) {
      await waitFor(() => expect(tab.location.href).toBe('blob:made'));
      expect((URL.createObjectURL as jest.Mock).mock.calls[0][0].type).toBe(shown);
      expect(tab.opener).toBeNull();
    } else {
      await waitFor(() => expect(saveBlob).toHaveBeenCalledWith(blob, 'a.bin'));
      expect(tab.close).toHaveBeenCalled();
      expect(tab.location.href).toBe('');
    }
  });
});
