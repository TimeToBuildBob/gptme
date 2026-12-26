// options.ts — server URL syncs, API key stays local-only
export {};

const DEFAULT_URL = 'http://localhost:5700';

interface StorageSync {
  serverUrl?: string;
  apiKey?: string;
}

interface StorageLocal {
  apiKey?: string;
}

function el<T extends HTMLElement>(id: string): T {
  return document.getElementById(id) as T;
}

async function loadSettings(): Promise<{ serverUrl: string; apiKey: string }> {
  const [syncData, localData] = await Promise.all([
    chrome.storage.sync.get(['serverUrl', 'apiKey']) as Promise<StorageSync>,
    chrome.storage.local.get(['apiKey']) as Promise<StorageLocal>,
  ]);

  let apiKey = localData.apiKey ?? '';
  if (!apiKey && syncData.apiKey) {
    apiKey = syncData.apiKey;
    await chrome.storage.local.set({ apiKey });
  }
  if (syncData.apiKey) {
    await chrome.storage.sync.remove('apiKey');
  }

  return {
    serverUrl: syncData.serverUrl ?? DEFAULT_URL,
    apiKey,
  };
}

/** The server's base URL, or null if the input is not an http(s) address. */
function normalizeServerUrl(input: string): string | null {
  const text = input.trim() || DEFAULT_URL;
  try {
    // `localhost:5700` would parse as a URL with the scheme `localhost:`.
    const url = new URL(text.includes('://') ? text : `http://${text}`);
    if (url.protocol !== 'http:' && url.protocol !== 'https:') return null;
    return (url.origin + url.pathname).replace(/\/+$/, '');
  } catch {
    return null;
  }
}

/** How long to wait for the server to answer a pairing request, as the web UI does. */
const PAIR_TIMEOUT_MS = 15_000;

/** Trade a pairing code for a key of this browser's own; returns an error text, or null on success. */
async function pairWithCode(serverUrl: string, code: string): Promise<string | null> {
  let response: Response;
  let body: { key?: string; error?: string };
  try {
    // One deadline for the answer and its body: a server that accepts the request and never
    // finishes must not leave the options page's fields disabled until it is reloaded.
    const signal = AbortSignal.timeout(PAIR_TIMEOUT_MS);
    response = await fetch(`${serverUrl}/api/v2/auth/pair`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code, name: 'Browser extension' }),
      signal,
    });
    body = (await response.json().catch((e) => {
      if (signal.aborted) throw e;
      return {};
    })) as { key?: string; error?: string };
  } catch (e) {
    if (e instanceof DOMException && e.name === 'TimeoutError') {
      return `${serverUrl} did not answer within ${PAIR_TIMEOUT_MS / 1000} s. Check that the server is running.`;
    }
    return `Cannot reach ${serverUrl}. Check that the server is running.`;
  }
  if (!response.ok || !body.key) {
    return body.error ?? `Pairing failed (${response.status}).`;
  }
  // The code is spent, so the new key must reach the field even if a write fails: Save then
  // stores the key and the address together. Storage never keeps the key beside another address.
  el<HTMLInputElement>('apiKey').value = body.key;
  let previous: string | undefined;
  let read = false;
  try {
    previous = ((await chrome.storage.local.get(['apiKey'])) as StorageLocal).apiKey;
    read = true;
    await chrome.storage.local.set({ apiKey: body.key });
    await chrome.storage.sync.set({ serverUrl });
  } catch (e) {
    // Put back what was stored, so key and address still belong together. If the old key could
    // not be read, nothing was written yet, and there is nothing to put back.
    if (read) {
      if (previous) await chrome.storage.local.set({ apiKey: previous }).catch(() => {});
      else await chrome.storage.local.remove('apiKey').catch(() => {});
    }
    return `Paired, but the settings could not be stored (${e instanceof Error ? e.message : e}). Press Save to keep this key.`;
  }
  return null;
}

document.addEventListener('DOMContentLoaded', async () => {
  const data = await loadSettings();

  el<HTMLInputElement>('serverUrl').value = data.serverUrl ?? DEFAULT_URL;
  el<HTMLInputElement>('apiKey').value = data.apiKey ?? '';

  el('pair-btn').addEventListener('click', async () => {
    const result = el('paired');
    const serverUrl = normalizeServerUrl(el<HTMLInputElement>('serverUrl').value);
    const code = el<HTMLInputElement>('pairCode').value.trim();
    if (!serverUrl || !code) {
      result.textContent = 'Enter the server address and the pairing code.';
      return;
    }
    // The key belongs to the address typed now: neither may change until the answer is in.
    const frozen = ['serverUrl', 'apiKey'].map((id) => el<HTMLInputElement>(id));
    const buttons = ['pair-btn', 'save-btn'].map((id) => el<HTMLButtonElement>(id));
    [...frozen, ...buttons].forEach((e) => (e.disabled = true));
    let error: string | null;
    try {
      error = await pairWithCode(serverUrl, code);
    } finally {
      [...frozen, ...buttons].forEach((e) => (e.disabled = false));
    }
    result.textContent = error ?? 'Paired ✓';
    if (!error) el<HTMLInputElement>('pairCode').value = '';
  });

  let hideSaved: ReturnType<typeof setTimeout> | undefined;
  el('save-btn').addEventListener('click', async () => {
    const saved = el('saved');
    // A pending hide from an earlier save must not take this message away.
    clearTimeout(hideSaved);
    const serverUrl = normalizeServerUrl(el<HTMLInputElement>('serverUrl').value);
    if (!serverUrl) {
      saved.textContent = 'Not saved: enter an address like http://localhost:5700';
      saved.classList.add('visible', 'error');
      return;
    }
    el<HTMLInputElement>('serverUrl').value = serverUrl;
    const apiKey = el<HTMLInputElement>('apiKey').value.trim() || undefined;

    await chrome.storage.sync.set({ serverUrl });
    if (apiKey) {
      await chrome.storage.local.set({ apiKey });
    } else {
      await chrome.storage.local.remove('apiKey');
    }
    await chrome.storage.sync.remove('apiKey');

    saved.textContent = 'Saved ✓';
    saved.classList.remove('error');
    saved.classList.add('visible');
    hideSaved = setTimeout(() => saved.classList.remove('visible'), 2500);
  });
});
