import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';
import path from 'node:path';

test('a room without an HLS source never downloads hls.js', async ({ page }) => {
  const scripts: string[] = [];
  page.on('request', request => {
    if (request.resourceType() === 'script') scripts.push(new URL(request.url()).pathname);
  });
  await page.goto(`/room/weight-${Date.now()}?user=weight@example.com`);
  await expect(page.getByLabel('Connected to the room')).toBeVisible();
  await page.waitForLoadState('networkidle');
  // The page itself was seen loading, so an empty result below means something.
  expect(scripts.some(script => script.includes('useHlsPlayer'))).toBe(true);
  expect(scripts.filter(script => /\/hls(__|\.)js/.test(script))).toEqual([]);
});

test('the room page re-renders once a second while a video plays, not on every media tick', () => {
  // React does not expose a render count to a page, so this pins the source:
  // the position is state of the whole room page, log and queue included.
  const source = readFileSync(path.resolve(import.meta.dirname, '../app/room/[id]/page.tsx'), 'utf8');
  const onTimeUpdate = source.match(/onTimeUpdate=\{\(time: number\) => \{([\s\S]*?)\n\s*\}\}/)?.[1];
  expect(onTimeUpdate).toContain('setActualPlayerTime(Math.floor(time));');
  expect(onTimeUpdate?.match(/set[A-Z]\w*\(/g)).toHaveLength(1);
});
