import { test, expect, type Page, type WebSocketRoute } from '@playwright/test';
import { randomUUID } from 'node:crypto';
import { stubAdaptiveStream } from './adaptive-fixture';

const VIDEO = 'https://youtu.be/buffering-sync';

async function openVideo(page: Page, label: string) {
  await stubAdaptiveStream(page, VIDEO);
  const seeks: number[] = [];
  let toPage: WebSocketRoute | undefined;
  await page.routeWebSocket(/\/ws\/e2e-buffering-/, (ws) => {
    toPage = ws;
    const server = ws.connectToServer();
    ws.onMessage((message) => {
      const msg = JSON.parse(String(message));
      if (msg.type === 'seek_request') seeks.push(msg.payload.timestamp);
      server.send(message);
    });
    server.onMessage((message) => {
      if (!['heartbeat', 'pong'].includes(JSON.parse(String(message)).type)) ws.send(message);
    });
  });
  await page.goto(`/room/e2e-buffering-${label}-${randomUUID()}?user=viewer@example.com`);
  await expect(page.getByLabel('Connected to the room')).toBeVisible();
  await page.getByPlaceholder('Paste video URL...').fill(VIDEO);
  await page.getByPlaceholder('Paste video URL...').press('Enter');
  const media = page.locator('video[data-stream-type="mse"]');
  await expect.poll(() => media.evaluate((video: HTMLVideoElement) => video.readyState))
    .toBeGreaterThanOrEqual(2);
  return {
    media,
    seeks,
    send: (type: string, timestamp: number) =>
      toPage!.send(JSON.stringify({ type, payload: { timestamp, is_playing: true } })),
  };
}

test('a room heartbeat leaves a stalled playhead alone and catches up at a bounded rate', async ({ page }) => {
  const { media, send } = await openVideo(page, 'heartbeat');
  await expect.poll(() => media.evaluate((video: HTMLVideoElement) => video.paused)).toBe(false);
  await page.getByRole('button', { name: 'Diagnostics panel' }).click();
  await media.evaluate((video: HTMLVideoElement) => {
    // Hold the media clock while the test delivers deterministic room ticks.
    let time = 0.2;
    Object.defineProperties(video, {
      currentTime: { get: () => time, set: (value: number) => { time = value; } },
      readyState: { configurable: true, value: HTMLMediaElement.HAVE_CURRENT_DATA },
      seeking: { value: false },
    });
  });
  const diagnostics = page.getByRole('region', { name: 'Diagnostics' });

  send('heartbeat', 4.5);
  await expect(diagnostics.getByText('4.50s', { exact: true })).toBeVisible();
  expect(await media.evaluate((video: HTMLVideoElement) => [video.currentTime, video.playbackRate]))
    .toEqual([0.2, 1]);

  await media.evaluate((video: HTMLVideoElement) => {
    Object.defineProperty(video, 'readyState', { value: HTMLMediaElement.HAVE_FUTURE_DATA });
  });
  send('heartbeat', 5);
  await expect(diagnostics.getByText('5.00s', { exact: true })).toBeVisible();
  expect(await media.evaluate((video: HTMLVideoElement) => [video.currentTime, video.playbackRate]))
    .toEqual([0.2, 1.1]);

  send('seek', 2.5);
  await expect.poll(() => media.evaluate((video: HTMLVideoElement) => [video.currentTime, video.playbackRate]))
    .toEqual([2.5, 1]);
});

test('media recovery cannot seek the room, while a scrub commits one room seek', async ({ page }) => {
  const { media, seeks, send } = await openVideo(page, 'seek-intent');
  const pause = page.getByRole('button', { name: 'Pause', exact: true });
  await page.getByTestId('control-bar').hover();
  await pause.click();
  await expect(page.getByText('Paused', { exact: true })).toBeVisible();

  // Model the engine moving the playhead after a buffer gap. Its native
  // seeked event is indistinguishable from any other media seek completion.
  await media.evaluate((video: HTMLVideoElement) => new Promise<void>((resolve) => {
    video.addEventListener('seeked', () => resolve(), { once: true });
    video.currentTime = 1.5;
  }));
  const slider = page.getByRole('slider', { name: 'Seek', exact: true });
  const box = (await slider.boundingBox())!;
  const y = box.y + box.height / 2;
  await page.mouse.move(box.x + box.width * 0.4, y);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width * 0.68, y, { steps: 5 });
  await page.mouse.up();
  await expect.poll(() => seeks.at(-1)).toBeGreaterThan(3.5);
  expect(seeks).toHaveLength(1);

  send('seek', 2);
  await expect.poll(() => media.evaluate((video: HTMLVideoElement) => video.currentTime)).toBeCloseTo(2);
  await expect(slider).toHaveValue('2');
  // A keyboard seek after the incoming command provides an observable
  // boundary for any outgoing echo and verifies accessible seeking.
  await slider.press('ArrowRight');
  await expect.poll(() => seeks.at(-1)).toBeCloseTo(2.1, 1);
  expect(seeks).toHaveLength(2);
});
