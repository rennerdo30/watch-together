import { expect, test } from '@playwright/test';
import { stubAdaptiveStream } from './adaptive-fixture';

test('player stats show the local buffer and the origin buffer for the selected tracks', async ({ page }) => {
    const source = 'https://youtu.be/buffer-status';
    await stubAdaptiveStream(page, source);
    const samples: URLSearchParams[] = [];
    await page.route('**/api/buffer-status?*', async (route) => {
        samples.push(new URL(route.request().url()).searchParams);
        await route.fulfill({ json: { seconds: 3.25, at_least: false } });
    });
    await page.goto(`/room/e2e-buffer-status-${Date.now()}?user=buffer%40example.com`);
    await expect(page.getByLabel('Connected to the room')).toBeVisible();
    const input = page.getByPlaceholder('Paste video URL...');
    await input.fill(source);
    await input.press('Enter');
    const media = page.locator('video[data-stream-type="mse"]');
    await expect.poll(() => media.evaluate((video: HTMLVideoElement) => video.readyState)).toBeGreaterThanOrEqual(2);
    await media.evaluate((video: HTMLVideoElement) => {
        video.pause();
        video.currentTime = 2.5;
        Object.defineProperty(video, 'buffered', {
            configurable: true,
            value: { length: 2, start: (i: number) => [2, 4][i], end: (i: number) => [3.75, 6][i] },
        });
    });
    expect(samples).toHaveLength(0);
    await page.getByRole('button', { name: 'Playback statistics' }).click();
    await expect(page.getByTestId('stat-client-buffer')).toHaveText('1.3 s');
    await expect(page.getByTestId('stat-server-buffer')).toHaveText('3.3 s');
    expect(samples[0].get('url')).toBe(source);
    expect(samples[0].get('video')).toBe('v0');
    expect(samples[0].get('audio')).toBe('a0');
    expect(Number(samples[0].get('t'))).toBeCloseTo(2.5);

    await media.evaluate((video: HTMLVideoElement) => { video.currentTime = 3.9; });
    await expect(page.getByTestId('stat-client-buffer')).toHaveText('0.0 s');
});
