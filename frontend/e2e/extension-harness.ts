import { readFileSync } from 'node:fs';
import path from 'node:path';

import type { Page } from '@playwright/test';

const REPO_ROOT = path.resolve(import.meta.dirname, '../..');
const EXTENSION = path.join(REPO_ROOT, 'extension');

export type FetchRule = {
  /** Substring matched against the full requested URL. */
  includes: string;
  status?: number;
  body?: unknown;
  contentType?: string;
  delayMs?: number;
};

type HarnessOptions = {
  local?: Record<string, unknown>;
  sync?: Record<string, unknown>;
  /** Session storage: what a stopped-and-restarted worker still finds. */
  session?: Record<string, unknown>;
  fetchRules?: FetchRule[];
  alarms?: Record<string, { periodInMinutes: number; scheduledTime: number }>;
  /** chrome.* namespaces to leave out, as a browser without the permission would. */
  omitApis?: string[];
  /** Tabs open when the worker starts, as `chrome.tabs.query` reports them. */
  tabs?: Array<{ id: number; url: string }>;
};

/**
 * Install enough of the Chrome extension API to execute the real background
 * worker in an ordinary Playwright page.
 *
 * The state objects stay visible as `window.__extensionLocal` and
 * `window.__extensionSync`, so a test can assert the exact persisted shape
 * after a connection attempt or migration.
 */
export async function loadBackground(page: Page, options: HarnessOptions = {}) {
  const manifest = JSON.parse(readFileSync(path.join(EXTENSION, 'manifest.json'), 'utf8'));
  await page.goto('about:blank');
  await page.evaluate(({ local, sync, session, fetchRules, alarms, omitApis, tabs, manifest }) => {
    const localState: Record<string, unknown> = structuredClone(local);
    const syncState: Record<string, unknown> = structuredClone(sync);
    const sessionState: Record<string, unknown> = structuredClone(session);
    const rules = structuredClone(fetchRules);
    const alarmState = structuredClone(alarms);

    function event() {
      const listeners: Array<(...args: unknown[]) => unknown> = [];
      return {
        listeners,
        addListener(listener: (...args: unknown[]) => unknown) {
          listeners.push(listener);
        },
      };
    }

    function storageArea(state: Record<string, unknown>) {
      return {
        async get(keys?: string[] | string | Record<string, unknown> | null) {
          if (keys == null) return { ...state };
          const result: Record<string, unknown> = {};
          const wanted = Array.isArray(keys)
            ? keys
            : typeof keys === 'string'
              ? [keys]
              : Object.keys(keys);
          for (const key of wanted) {
            // Copies, as the real API returns: a value read is a snapshot,
            // and mutating it does not touch what is stored.
            if (key in state) result[key] = structuredClone(state[key]);
            else if (typeof keys === 'object' && !Array.isArray(keys) && keys !== null) {
              result[key] = keys[key];
            }
          }
          return result;
        },
        async set(values: Record<string, unknown>) {
          Object.assign(state, structuredClone(values));
        },
        async remove(keys: string[] | string) {
          for (const key of Array.isArray(keys) ? keys : [keys]) delete state[key];
        },
        async clear() {
          for (const key of Object.keys(state)) delete state[key];
        },
      };
    }

    const permissionsAdded = event();
    const permissionsRemoved = event();
    const onMessage = event();
    const onInstalled = event();
    const onStartup = event();
    const onAlarm = event();
    const onCompleted = event();
    const onTabUpdated = event();
    const onTabRemoved = event();
    const onFocusChanged = event();
    const onIdleStateChanged = event();
    const badgeState: Record<string, unknown> = { text: '' };
    const openTabs = structuredClone(tabs);
    const tabUpdates: Array<{ tabId: number; props: Record<string, unknown> }> = [];

    Object.assign(window, {
      __extensionLocal: localState,
      __extensionSync: syncState,
      __extensionSession: sessionState,
      __extensionAlarms: alarmState,
      __extensionEvents: {
        permissionsAdded, permissionsRemoved, onMessage, onInstalled,
        onCompleted, onTabUpdated, onTabRemoved, onAlarm, onStartup,
        onFocusChanged, onIdleStateChanged,
      },
      __removedPermissions: [] as string[],
      __extensionBadge: badgeState,
      __extensionTabUpdates: tabUpdates,
    });

    Object.assign(window, {
      chrome: {
        storage: {
          local: storageArea(localState),
          sync: storageArea(syncState),
          session: storageArea(sessionState),
        },
        permissions: {
          async contains() { return true; },
          async request() { return true; },
          async remove({ origins }: { origins: string[] }) {
            (window as unknown as { __removedPermissions: string[] })
              .__removedPermissions.push(...origins);
            return true;
          },
          onAdded: permissionsAdded,
          onRemoved: permissionsRemoved,
        },
        runtime: {
          onMessage,
          onInstalled,
          onStartup,
          async sendMessage() { return undefined; },
          getManifest() { return manifest; },
        },
        action: {
          async setBadgeText({ text }: { text: string }) { badgeState.text = text; },
          async setBadgeBackgroundColor({ color }: { color: string }) { badgeState.color = color; },
        },
        alarms: {
          async get(name: string) { return alarmState[name]; },
          async create(name: string, info: { periodInMinutes: number; delayInMinutes?: number }) {
            alarmState[name] = { ...info, scheduledTime: Date.now() + (info.delayInMinutes ?? info.periodInMinutes) * 60_000 };
          },
          async clear(name: string) { delete alarmState[name]; return true; },
          onAlarm,
        },
        cookies: { async getAll() { return []; } },
        tabs: {
          async query() { return structuredClone(openTabs); },
          async update(tabId: number, props: Record<string, unknown>) {
            tabUpdates.push({ tabId, props });
            return { id: tabId, ...props };
          },
          onUpdated: onTabUpdated,
          onRemoved: onTabRemoved,
        },
        webRequest: { onCompleted },
        windows: { WINDOW_ID_NONE: -1, onFocusChanged },
        idle: { onStateChanged: onIdleStateChanged },
      },
    });

    for (const api of omitApis) {
      delete (window as unknown as { chrome: Record<string, unknown> }).chrome[api];
    }

    window.fetch = async (input: RequestInfo | URL) => {
      const url = String(input);
      const rule = rules.find((candidate) => url.includes(candidate.includes));
      if (!rule) throw new Error(`Unexpected fetch: ${url}`);
      if (rule.delayMs) await new Promise((resolve) => setTimeout(resolve, rule.delayMs));
      return new Response(JSON.stringify(rule.body ?? {}), {
        status: rule.status ?? 200,
        headers: {
          'Content-Type': rule.contentType ?? 'application/json',
        },
      });
    };
  }, {
    local: options.local ?? {},
    sync: options.sync ?? {},
    session: options.session ?? {},
    fetchRules: options.fetchRules ?? [],
    alarms: options.alarms ?? {},
    omitApis: options.omitApis ?? [],
    tabs: options.tabs ?? [],
    manifest,
  });

  await page.addScriptTag({
    content: readFileSync(path.join(EXTENSION, 'background.js'), 'utf8'),
  });
}

/** Load a real extension HTML page and script against a mocked Chrome API. */
export async function loadExtensionPage(
  page: Page,
  relativeHtml: string,
  relativeScript: string,
  chromeSetup: string,
) {
  const html = readFileSync(path.join(EXTENSION, relativeHtml), 'utf8');
  const script = readFileSync(path.join(EXTENSION, relativeScript), 'utf8');
  // Every stylesheet the page links (the shared theme and its own), inlined.
  const inlineCss = (href: string) =>
    readFileSync(path.join(EXTENSION, path.dirname(relativeHtml), href), 'utf8');

  // Both setup and the actual script are present before DOMContentLoaded, as
  // they are in the extension itself. Escaping the closing tag keeps embedded
  // source from terminating the wrapper early.
  const document = html
    .replace(/<link[^>]+href="([^"]+\.css)"[^>]*>/g, (_, href: string) => `<style>${inlineCss(href)}</style>`)
    .replace(/<script[^>]+src="[^"]+"[^>]*><\/script>/,
      `<script>${chromeSetup}</script><script>${script.replace(/<\/script>/gi, '<\\/script>')}</script>`);

  await page.goto(`data:text/html;charset=utf-8,${encodeURIComponent(document)}`);
}
