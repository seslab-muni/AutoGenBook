import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest';

/**
 * On Windows `AltGr` arrives as `Ctrl+Alt`: the heading shortcuts must not take the characters it
 * types (Czech `AltGr+1` is `~`, `AltGr+7` is `` ` ``). `prosemirror-keymap` reads the platform when
 * it is loaded, so the driver is loaded afresh with a Windows platform.
 */
describe('Ctrl+Alt on Windows', () => {
  const platform = Object.getOwnPropertyDescriptor(Navigator.prototype, 'platform');
  beforeAll(() => {
    Object.defineProperty(Navigator.prototype, 'platform', {
      get: () => 'Win32',
      configurable: true,
    });
    vi.resetModules();
  });
  afterAll(() => {
    if (platform) Object.defineProperty(Navigator.prototype, 'platform', platform);
    vi.resetModules();
  });

  it('types what AltGr gives and still takes Ctrl+Alt+digit where the key is the digit', async () => {
    const { atSource, makeDriver, pressKey, setSelection } = await import('./core-driver');
    const driver = makeDriver('Text\n');
    setSelection(driver.core, atSource(driver.core, 2));
    // Czech AltGr+1: the key is `~`, the key code the digit's.
    expect(pressKey(driver, '~', { ctrl: true, alt: true, keyCode: 49 }).handled).toBe(false);
    expect(driver.core.text).toBe('Text\n');
    expect(pressKey(driver, '1', { ctrl: true, alt: true, keyCode: 49 }).handled).toBe(true);
    expect(driver.core.text).toBe('# Text\n');
  });
});
