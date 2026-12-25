import { initConversation } from '@/stores/conversations';
import { trackToolTurn } from '../toolSnapshots';

describe('trackToolTurn silence timer', () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  it('survives a client whose refreshEventState returns nothing', () => {
    const id = 'silence-timer-conv';
    initConversation(id);
    // The shape most test clients and offline clients have: a bare stub.
    const refreshEventState = jest.fn();
    const subscribeToEvents = jest.fn(
      (_id: string, callbacks: Record<string, unknown>) => callbacks
    );
    const tracked = trackToolTurn({ subscribeToEvents, refreshEventState } as never, {
      current: false,
    });
    const callbacks = tracked.subscribeToEvents(id, {
      onToolExecuting: jest.fn(),
      onToolComplete: jest.fn(),
    } as never) as unknown as {
      onToolExecuting: (id: string) => void;
      onToolComplete: (...a: unknown[]) => void;
    };
    callbacks.onToolExecuting('t1');
    callbacks.onToolComplete('t1', 10, true);

    expect(() => jest.advanceTimersByTime(5000)).not.toThrow();
    expect(refreshEventState).toHaveBeenCalledWith(id);
  });
});
