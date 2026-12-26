import { afterEach, describe, expect, it, jest } from '@jest/globals';
import type { TextHit } from '@/types/conversation';
import type { NavigateFunction } from 'react-router-dom';
import { openHit } from '../openAtMessage';

const hit = { id: 'abc', message_index: 3, serverId: 'srv-2' } as unknown as TextHit;

function destinationOf(navigate: { mock: { calls: unknown[][] } }): string {
  return navigate.mock.calls[0][0] as string;
}

describe('openHit', () => {
  afterEach(() => {
    jest.restoreAllMocks();
  });

  it('adds the server of the hit to the URL', () => {
    const navigate = jest.fn();
    openHit(navigate as unknown as NavigateFunction, hit, 'word');
    expect(destinationOf(navigate)).toMatch(/\?server=srv-2$/);
  });

  it('keeps the URL bare when there is nothing to add', () => {
    const navigate = jest.fn();
    openHit(navigate as unknown as NavigateFunction, { ...hit, serverId: undefined }, 'word');
    expect(destinationOf(navigate)).not.toContain('?');
  });

  it('does not depend on URLSearchParams.size (missing before Safari 17)', () => {
    // Engines without `size` read it as undefined.
    jest
      .spyOn(URLSearchParams.prototype, 'size', 'get')
      .mockReturnValue(undefined as unknown as number);
    const navigate = jest.fn();
    openHit(navigate as unknown as NavigateFunction, hit, 'word', { queryString: 'demo=1' });
    expect(destinationOf(navigate)).toMatch(/\?(demo=1&server=srv-2|server=srv-2&demo=1)$/);
  });
});
