import { expect, test } from '@playwright/test';
import { stubAdaptiveStream } from './adaptive-fixture';

test('the seek bar measures both buffers forward from the playhead', async ({ page }) => {
    const source = 'https://youtu.be/buffer-status';
    await stubAdaptiveStream(page, source);
    const samples: URLSearchParams[] = [];
    await page.route('**/api/buffer-status?*', async (route) => {
        const params = new URL(route.request().url()).searchParams;
        samples.push(params);
        const position = Number(params.get('t'));
        await route.fulfill({
            json: { seconds: Math.abs(position - 2.5) < 0.01 ? 3.25 : 0, at_least: false },
        });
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
    const client = page.getByTestId('timeline-client-buffer');
    const server = page.getByTestId('timeline-server-buffer');
    await expect(client).toHaveText('Client 1.3 s');
    await expect(server).toHaveText('Server 3.3 s');

    const clientRange = page.getByTestId('client-buffer-range');
    await expect(clientRange).toHaveCount(1);
    const duration = Number(await page.getByRole('slider', { name: 'Seek' }).getAttribute('max'));
    const measure = (range: HTMLElement) => [parseFloat(range.style.left), parseFloat(range.style.width)];
    const [clientLeft, clientWidth] = await clientRange.evaluate(measure);
    expect(clientLeft).toBeCloseTo(250 / duration);
    expect(clientWidth).toBeCloseTo(125 / duration);

    const serverRange = page.getByTestId('server-buffer-range');
    const [left, width] = await serverRange.evaluate(measure);
    expect(left).toBeCloseTo(250 / duration);
    expect(width).toBeCloseTo(325 / duration);
    const sample = samples.find((params) => Math.abs(Number(params.get('t')) - 2.5) < 0.01)!;
    expect(sample.get('url')).toBe(source);
    expect(sample.get('video')).toBe('v0');
    expect(sample.get('audio')).toBe('a0');

    await media.evaluate((video: HTMLVideoElement) => { video.currentTime = 3.9; });
    await expect(client).toHaveText('Client 0.0 s');
    await expect(clientRange).toHaveCount(0);
    await expect(serverRange).toHaveCount(0);
});
