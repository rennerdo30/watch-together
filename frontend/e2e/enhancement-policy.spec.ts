import { test, expect } from '@playwright/test';
import { NetworkLadder, RenderBudget, neuralFits, outputSize } from '../lib/upscaling/policy';
import { patchWebSR } from '../scripts/websr-patches.mjs';

test('output fits the display and allocation limits without changing aspect ratio', () => {
  expect(outputSize(1920, 1080, 960, 540, 1)).toBeNull();
  expect(outputSize(1280, 720, 2560, 1440, 1)).toEqual({ width: 2560, height: 1440 });
  expect(outputSize(0, 720, 2560, 1440, 1)).toBeNull();
  expect(outputSize(1280, 720, 2560, 1440, NaN)).toBeNull();
  const huge = outputSize(1920, 1080, 7680, 4320, 3)!;
  expect(huge.width * huge.height).toBeLessThanOrEqual(3840 * 2160);
  expect(neuralFits(3840, 2160)).toBe(false);
  expect(neuralFits(1920, 1080)).toBe(true);
  expect(neuralFits(9000, 100)).toBe(false);
});

test('sporadic slow frames do not disable enhancement but sustained overload does', () => {
  const budget = new RenderBudget();
  for (let i = 0; i < 44; i++) expect(budget.observe(i === 0 ? 500 : 4, 16.67)).toBe(false);
  expect(budget.observe(4, 16.67)).toBe(false);
  for (let i = 0; i < 44; i++) expect(budget.observe(25, 16.67)).toBe(false);
  expect(budget.observe(25, 16.67)).toBe(true);
});

const HD = 1280 * 720;
const FILM_FRAME_MS = 1000 / 24;

/** Feeds steady frames and returns the network in use afterwards. */
function run(ladder: NetworkLadder, ms: number, frames: number, pixels = HD, interval = FILM_FRAME_MS) {
  for (let i = 0; i < frames; i++) ladder.observe(ms, interval, pixels);
  return ladder.size;
}

test('a fast GPU climbs to the best network one measured step at a time', () => {
  const ladder = new NetworkLadder();
  expect(ladder.size).toBe('s');
  expect(run(ladder, 2, 29)).toBe('s');
  expect(run(ladder, 2, 1)).toBe('m');
  // The medium network is measured in its own right before the large is tried.
  expect(run(ladder, 5, 29)).toBe('m');
  expect(run(ladder, 5, 1)).toBe('l');
  expect(run(ladder, 5, 60)).toBe('l');
});

test('a GPU without room for the next network never tries it', () => {
  expect(run(new NetworkLadder(), 8, 300)).toBe('s');
  // The same GPU has half the time at 60 fps.
  expect(run(new NetworkLadder(), 4, 300, HD, 1000 / 60)).toBe('s');
});

test('a network that proved too slow is not tried again at that picture size', () => {
  const ladder = new NetworkLadder();
  run(ladder, 2, 30);
  expect(ladder.stepDown()).toBe(true);
  expect(run(ladder, 2, 300)).toBe('s');
  expect(ladder.stepDown()).toBe(false);
  ladder.reset();
  expect(run(ladder, 2, 30)).toBe('m');
});

test('the large network is kept to 720p', () => {
  expect(run(new NetworkLadder(), 1, 300)).toBe('l');
  expect(run(new NetworkLadder(), 1, 300, 1920 * 1080)).toBe('m');
});

test('an unexpected WebSR bundle fails the build instead of losing the edge fixes', () => {
  expect(() => patchWebSR('something else entirely')).toThrow('WebSR bundle changed');
});
