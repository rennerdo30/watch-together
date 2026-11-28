'use client';

import { useEffect, useId, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { Check, Copy, Download, ExternalLink, Globe, Home, Lock, Palette, Shield, Trash2, Upload, UserRound, X } from 'lucide-react';
import toast from 'react-hot-toast';
import { ColorModeToggle } from '@/components/color-mode-toggle';
import { SETTINGS_BUTTON, SETTINGS_PRIMARY_BUTTON, SettingRow, SettingsGroup, Switch } from '@/components/settings-ui';
import {
    clearUserEgress, extensionDownloadUrl, getExtensionToken, getUserEgress,
    regenerateExtensionToken, testUserEgress, updateUserEgress,
    type CookieStatus, type ExtensionToken, type UserEgressMode, type UserEgressStatus, type UserSettings,
} from '@/lib/api';
import {
    COOKIE_MEMORY_TTL_MINUTES, COPY_FEEDBACK_DURATION_MS, EXTENSION_SOURCE_URL, EXTENSION_STORE_URL,
    FONT_SIZE_MAX, FONT_SIZE_MIN,
} from '@/lib/constants';
import { SPONSORBLOCK_CATEGORIES, SPONSORBLOCK_LICENSE, SPONSORBLOCK_SITE, SPONSOR_CATEGORY_LABELS, type SponsorBlockSettings } from '@/lib/sponsorblock';
import { CUSTOM_THEME_ID, THEMES, createCustomTheme, type Theme } from '@/lib/themes';
import { cn, getErrorMessage } from '@/lib/utils';

export type RoomSettingsSection = 'room' | 'appearance' | 'account';
type SectionId = RoomSettingsSection;

const SECTIONS: { id: SectionId; label: string; icon: typeof Home; adminOnly?: boolean }[] = [
    { id: 'room', label: 'Room', icon: Home, adminOnly: true },
    { id: 'appearance', label: 'Appearance', icon: Palette },
    { id: 'account', label: 'Account', icon: UserRound },
];

export interface RoomSettingsDialogProps {
    onClose: () => void;
    /** Open on this section instead of the viewer's default. */
    initialSection?: RoomSettingsSection;
    isAdmin: boolean;
    /** Whether the viewer has an identity (a guest has no account settings). */
    signedIn: boolean;
    roomId: string;
    roomName: string;
    onRename: (name: string) => void;
    isPermanent: boolean;
    onTogglePermanent: () => void;
    sponsorBlock: SponsorBlockSettings;
    onSponsorBlockChange: (settings: SponsorBlockSettings) => void;
    activeTheme: Theme;
    onThemeChange: (theme: Theme) => void;
    fontSize: number;
    onFontSizeChange: (size: number) => void;
    useProxy: boolean;
    onProxyChange: (enabled: boolean) => void;
    isLoadingCookies: boolean;
    hasSavedCookies: boolean;
    cookieStatus: CookieStatus | null;
    onForgetCookies: () => Promise<void>;
    userSettings: UserSettings | null;
    onUserSettingsChange: (patch: Partial<UserSettings>) => Promise<void>;
}

/**
 * Room settings: one section at a time, chosen from a list on the left (a row
 * of tabs on a phone). A room admin opens on the room's own settings; anyone
 * else on appearance.
 */
export function RoomSettingsDialog(props: RoomSettingsDialogProps) {
    const { onClose, isAdmin, initialSection } = props;
    const sections = SECTIONS.filter((section) => isAdmin || !section.adminOnly);
    const [section, setSection] = useState<SectionId>(initialSection ?? sections[0].id);
    const titleId = useId();
    const current = sections.find((s) => s.id === section) ?? sections[0];

    return (
        <div className="fixed inset-0 z-[100] flex items-center justify-center p-3 sm:p-6">
            <button
                type="button"
                aria-label="Close settings"
                tabIndex={-1}
                className="absolute inset-0 cursor-default bg-black/70 backdrop-blur-sm"
                onClick={onClose}
            />
            <div
                role="dialog"
                aria-modal="true"
                aria-labelledby={titleId}
                className="relative flex h-[min(40rem,92dvh)] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-white/10 bg-[color:var(--bg-elevated)] shadow-2xl sm:flex-row"
            >
                <nav aria-label="Settings sections" className="flex shrink-0 gap-1 overflow-x-auto border-b border-white/10 p-2 sm:w-52 sm:flex-col sm:border-b-0 sm:border-r sm:p-3">
                    <h2 id={titleId} className="ui-heading hidden px-2.5 pb-3 pt-1 sm:block">Settings</h2>
                    {sections.map(({ id, label, icon: Icon }) => (
                        <button
                            key={id}
                            type="button"
                            aria-current={id === current.id ? 'page' : undefined}
                            onClick={() => setSection(id)}
                            className={cn(
                                'flex h-9 shrink-0 items-center gap-2.5 rounded-lg px-2.5 text-sm font-medium transition-colors',
                                id === current.id
                                    ? 'bg-white/10 text-white'
                                    : 'text-neutral-400 hover:bg-white/5 hover:text-neutral-100',
                            )}
                        >
                            <Icon aria-hidden="true" className="h-4 w-4" />
                            {label}
                        </button>
                    ))}
                </nav>
                <div className="flex min-h-0 min-w-0 flex-1 flex-col">
                    <header className="flex h-14 shrink-0 items-center justify-between gap-4 border-b border-white/10 px-5">
                        <p className="ui-heading">{current.label}</p>
                        <button
                            type="button"
                            onClick={onClose}
                            aria-label="Close settings"
                            className="-mr-1.5 flex h-8 w-8 items-center justify-center rounded-lg text-neutral-400 transition-colors hover:bg-white/5 hover:text-white"
                        >
                            <X aria-hidden="true" className="h-4 w-4" />
                        </button>
                    </header>
                    <div className="min-h-0 flex-1 overflow-y-auto px-5 py-3">
                        {current.id === 'room' && <RoomSection {...props} />}
                        {current.id === 'appearance' && <AppearanceSection {...props} />}
                        {current.id === 'account' && <AccountSection {...props} />}
                    </div>
                </div>
            </div>
        </div>
    );
}

function RoomSection({ roomId, roomName, onRename, isPermanent, onTogglePermanent, sponsorBlock, onSponsorBlockChange }: RoomSettingsDialogProps) {
    const nameId = useId();
    return (
        <>
            <SettingsGroup title="General">
                <SettingRow title="Room name" htmlFor={nameId} description={`Shown instead of the room id. The link stays /room/${roomId}.`}>
                    <form
                        className="flex gap-2"
                        onSubmit={(event) => {
                            event.preventDefault();
                            onRename(String(new FormData(event.currentTarget).get('roomName') ?? '').trim());
                        }}
                    >
                        <input
                            id={nameId}
                            name="roomName"
                            key={roomName}
                            defaultValue={roomName}
                            maxLength={60}
                            placeholder={roomId}
                            className="h-8 min-w-0 flex-1 rounded-lg border border-white/10 bg-white/5 px-3 text-sm text-white placeholder:text-neutral-500 focus:outline-none"
                        />
                        <button type="submit" className={SETTINGS_PRIMARY_BUTTON}>Save</button>
                    </form>
                </SettingRow>
                <SettingRow
                    title="Keep this room"
                    description="The room stays when everyone has left, instead of closing after five minutes."
                    control={<Switch checked={isPermanent} onChange={onTogglePermanent} label="Keep this room" />}
                />
            </SettingsGroup>
            <SettingsGroup title="SponsorBlock">
                <SettingRow
                    testId="sponsorblock-settings"
                    title="Skip SponsorBlock segments"
                    description={(
                        <>
                            Segments the community marked in YouTube videos are skipped for everyone in the room.{' '}
                            {/* Required by the data's licence (CC BY-NC-SA 4.0), in SponsorBlock's own attribution wording. */}
                            Uses <a href={SPONSORBLOCK_SITE} target="_blank" rel="noopener noreferrer" className="underline underline-offset-2 hover:text-neutral-100">SponsorBlock</a> data,
                            licensed under <a href={SPONSORBLOCK_LICENSE} target="_blank" rel="noopener noreferrer" className="underline underline-offset-2 hover:text-neutral-100">CC BY-NC-SA 4.0</a>.
                        </>
                    )}
                    control={(
                        <Switch
                            checked={sponsorBlock.enabled}
                            onChange={(enabled) => onSponsorBlockChange({ ...sponsorBlock, enabled })}
                            label="Skip SponsorBlock segments"
                        />
                    )}
                >
                    <fieldset disabled={!sponsorBlock.enabled} className="disabled:opacity-50">
                        <legend className="sr-only">Segments to skip</legend>
                        <div className="flex flex-wrap gap-1.5">
                            {SPONSORBLOCK_CATEGORIES.map((category) => {
                                const checked = sponsorBlock.categories.includes(category);
                                return (
                                    <label
                                        key={category}
                                        className={cn(
                                            'relative inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium transition-colors has-[:disabled]:cursor-not-allowed has-[:focus-visible]:outline has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-[color:var(--accent-primary)]',
                                            checked
                                                ? 'border-[color:var(--accent-primary)]/50 bg-[color:var(--accent-glow)] text-white'
                                                : 'border-white/10 text-neutral-400 hover:text-neutral-100',
                                        )}
                                    >
                                        <input
                                            type="checkbox"
                                            className="absolute inset-0 cursor-pointer opacity-0 disabled:cursor-not-allowed"
                                            checked={checked}
                                            onChange={() => onSponsorBlockChange({
                                                ...sponsorBlock,
                                                categories: checked
                                                    ? sponsorBlock.categories.filter((c) => c !== category)
                                                    : [...sponsorBlock.categories, category],
                                            })}
                                        />
                                        {checked && <Check aria-hidden="true" className="h-3 w-3" />}
                                        {SPONSOR_CATEGORY_LABELS[category]}
                                    </label>
                                );
                            })}
                        </div>
                    </fieldset>
                </SettingRow>
            </SettingsGroup>
        </>
    );
}

function AppearanceSection({ activeTheme, onThemeChange, fontSize, onFontSizeChange }: RoomSettingsDialogProps) {
    const sizeId = useId();
    const customId = useId();
    const isCustom = activeTheme.id === CUSTOM_THEME_ID;
    return (
        <SettingsGroup>
            <SettingRow title="Color mode" control={<ColorModeToggle variant="segmented" />} />
            <SettingRow title="Accent color" description="Buttons, links, the progress bar and selections.">
                <div role="radiogroup" aria-label="Accent color" className="flex flex-wrap items-center gap-2.5">
                    {THEMES.map((theme) => (
                        <SwatchButton
                            key={theme.id}
                            theme={theme}
                            selected={activeTheme.id === theme.id}
                            onSelect={() => onThemeChange(theme)}
                        />
                    ))}
                    {/* The last swatch is a color picker; a picked color applies at once. */}
                    <label
                        htmlFor={customId}
                        title="Custom color"
                        className={cn(
                            'relative flex h-8 w-8 cursor-pointer items-center justify-center rounded-full ring-offset-2 ring-offset-[color:var(--bg-elevated)] [background:conic-gradient(#f06262,#f0c04b,#2fc4b2,#8b8ff0,#f06262)]',
                            isCustom && 'ring-2 ring-white',
                        )}
                    >
                        <span className="sr-only">Custom color</span>
                        <input
                            id={customId}
                            type="color"
                            role="radio"
                            aria-checked={isCustom}
                            aria-label="Custom color"
                            value={isCustom ? activeTheme.dark.accent : THEMES[0].dark.accent}
                            onChange={(event) => onThemeChange(createCustomTheme(event.target.value))}
                            className="absolute inset-0 cursor-pointer opacity-0"
                        />
                        {isCustom && <span className="theme-swatch h-4 w-4 rounded-full" style={swatchStyle(activeTheme)} />}
                    </label>
                </div>
            </SettingRow>
            <SettingRow
                title="Text size"
                htmlFor={sizeId}
                description="Chat, queue and member names."
                control={(
                    <>
                        <input
                            id={sizeId}
                            type="range"
                            min={FONT_SIZE_MIN}
                            max={FONT_SIZE_MAX}
                            value={fontSize}
                            onChange={(event) => onFontSizeChange(Number(event.target.value))}
                            className="w-32 cursor-pointer accent-[color:var(--accent-primary)]"
                        />
                        <span className="ui-meta ui-numeric w-10 text-right">{fontSize} px</span>
                    </>
                )}
            />
        </SettingsGroup>
    );
}

function swatchStyle(theme: Theme) {
    return { '--swatch-dark': theme.dark.accent, '--swatch-light': theme.light.accent } as CSSProperties;
}

function SwatchButton({ theme, selected, onSelect }: { theme: Theme; selected: boolean; onSelect: () => void }) {
    return (
        <button
            type="button"
            role="radio"
            aria-checked={selected}
            aria-label={theme.name}
            title={theme.name}
            onClick={onSelect}
            data-theme-swatch={theme.id}
            style={swatchStyle(theme)}
            className={cn(
                'theme-swatch flex h-8 w-8 items-center justify-center rounded-full ring-offset-2 ring-offset-[color:var(--bg-elevated)] transition-shadow',
                selected ? 'ring-2 ring-white' : 'hover:ring-2 hover:ring-white/30',
            )}
        />
    );
}

function AccountSection({
    signedIn, isLoadingCookies, hasSavedCookies, cookieStatus, onForgetCookies,
    userSettings, onUserSettingsChange, useProxy, onProxyChange,
}: RoomSettingsDialogProps) {
    const [isForgetting, setIsForgetting] = useState(false);
    const time = (seconds: number) => new Date(seconds * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    const cookieText = isLoadingCookies
        ? 'Checking…'
        : hasSavedCookies
            ? `In memory${cookieStatus?.synced_at ? `, synced ${time(cookieStatus.synced_at)}` : ''}${cookieStatus?.expires_at ? `, kept until ${time(cookieStatus.expires_at)}` : ''}`
            : 'No cookies on the server';
    return (
        <>
            <SettingsGroup title="Signed-in session">
                <SettingRow
                    testId="cookie-status"
                    title={<span className="flex items-center gap-1.5"><Lock aria-hidden="true" className="h-3.5 w-3.5 text-neutral-400" />{cookieText}</span>}
                    description={`With the browser extension connected, the room can play age-restricted and bot-checked videos with your session. Your cookies stay in the server's memory and are dropped ${COOKIE_MEMORY_TTL_MINUTES} minutes after the last sync. While you're in a room, YouTube, Twitch and Kick links other members paste can use your session.`}
                    control={hasSavedCookies && (
                        <button
                            type="button"
                            disabled={isForgetting}
                            onClick={async () => {
                                setIsForgetting(true);
                                try { await onForgetCookies(); } finally { setIsForgetting(false); }
                            }}
                            className={SETTINGS_BUTTON}
                        >
                            {isForgetting ? 'Forgetting…' : 'Forget now'}
                        </button>
                    )}
                />
                {signedIn && (
                    <SettingRow
                        testId="youtube-history-setting"
                        title="Update my YouTube watch history"
                        description={hasSavedCookies
                            ? 'Videos the room watches appear in your YouTube history and remember where you stopped.'
                            : 'Connect the browser extension first; this uses your session.'}
                        control={(
                            <Switch
                                checked={Boolean(userSettings?.youtube_history)}
                                disabled={!hasSavedCookies || userSettings === null}
                                onChange={(youtube_history) => onUserSettingsChange({ youtube_history })}
                                label="Update my YouTube watch history"
                            />
                        )}
                    />
                )}
            </SettingsGroup>
            <ExtensionGroup signedIn={signedIn} />
            {signedIn && <YouTubeEgressGroup />}
            <SettingsGroup title="Network">
                <SettingRow
                    title="Proxy mode"
                    description="Streams load through this server, which most sites need. Off fetches them straight from the source."
                    control={<Switch checked={useProxy} onChange={onProxyChange} label="Proxy mode" />}
                />
            </SettingsGroup>
        </>
    );
}

const EGRESS_MODES: { id: UserEgressMode; label: string }[] = [
    { id: 'auto', label: 'Server exits' },
    { id: 'proxy', label: 'My proxy' },
    { id: 'wireguard', label: 'My WireGuard' },
];

function YouTubeEgressGroup() {
    const [status, setStatus] = useState<UserEgressStatus | null>(null);
    const [selectedMode, setSelectedMode] = useState<UserEgressMode>('auto');
    const [proxyInput, setProxyInput] = useState('');
    const [wgInput, setWgInput] = useState('');
    const [wgFileName, setWgFileName] = useState<string | null>(null);
    const [isSaving, setIsSaving] = useState(false);
    const [isTesting, setIsTesting] = useState(false);
    const [isClearing, setIsClearing] = useState(false);
    const [testSummary, setTestSummary] = useState<{ ok: boolean; text: string } | null>(null);
    const fileInputRef = useRef<HTMLInputElement | null>(null);
    const proxyId = useId();
    const wgId = useId();

    useEffect(() => {
        let cancelled = false;
        getUserEgress()
            .then((data) => {
                if (cancelled) return;
                setStatus(data);
                setSelectedMode(data.mode);
            })
            .catch((err) => console.error('[Settings] Could not load YouTube routing:', err));
        return () => { cancelled = true; };
    }, []);

    const serverExitBadges = status?.server_exits ?? [];

    const handleModeSelect = async (nextMode: UserEgressMode) => {
        setSelectedMode(nextMode);
        setTestSummary(null);
        if (!status) return;
        const canSwitchImmediately =
            nextMode === 'auto'
            || (nextMode === 'proxy' && status.has_proxy)
            || (nextMode === 'wireguard' && status.has_wireguard);
        if (!canSwitchImmediately || nextMode === status.mode) return;
        setIsSaving(true);
        try {
            const updated = await updateUserEgress({ mode: nextMode });
            setStatus(updated);
            toast.success('YouTube routing updated');
        } catch (err: unknown) {
            toast.error(getErrorMessage(err, 'Could not switch routing mode'));
        } finally {
            setIsSaving(false);
        }
    };

    const handleSaveProxy = async (event: React.FormEvent) => {
        event.preventDefault();
        const trimmed = proxyInput.trim();
        if (!trimmed && !status?.has_proxy) {
            toast.error('Enter a proxy URL (http://, https://, or socks5://)');
            return;
        }
        setIsSaving(true);
        setTestSummary(null);
        try {
            const updated = await updateUserEgress({
                mode: 'proxy',
                ...(trimmed ? { proxy_url: trimmed } : {}),
            });
            setStatus(updated);
            setSelectedMode(updated.mode);
            setProxyInput('');
            toast.success('Personal proxy saved (credentials encrypted)');
        } catch (err: unknown) {
            toast.error(getErrorMessage(err, 'Could not save proxy'));
        } finally {
            setIsSaving(false);
        }
    };

    const handleSaveWireGuard = async (event: React.FormEvent) => {
        event.preventDefault();
        const trimmed = wgInput.trim();
        if (!trimmed && !status?.has_wireguard) {
            toast.error('Upload or paste a WireGuard .conf file');
            return;
        }
        setIsSaving(true);
        setTestSummary(null);
        try {
            const updated = await updateUserEgress({
                mode: 'wireguard',
                ...(trimmed ? { wireguard_config: trimmed } : {}),
            });
            setStatus(updated);
            setSelectedMode(updated.mode);
            setWgInput('');
            setWgFileName(null);
            toast.success('WireGuard config validated and encrypted');
        } catch (err: unknown) {
            toast.error(getErrorMessage(err, 'Invalid WireGuard configuration'));
        } finally {
            setIsSaving(false);
        }
    };

    const handleFileChange = async (event: React.ChangeEvent<HTMLInputElement>) => {
        const file = event.target.files?.[0];
        event.target.value = '';
        if (!file) return;
        if (file.size > 16 * 1024) {
            toast.error('WireGuard config file is too large (max 16 KB)');
            return;
        }
        try {
            const text = await file.text();
            setWgInput(text);
            setWgFileName(file.name);
        } catch {
            toast.error('Could not read the selected file');
        }
    };

    const handleFallbackChange = async (fallback_to_server: boolean) => {
        if (!status) return;
        setIsSaving(true);
        try {
            const updated = await updateUserEgress({ fallback_to_server });
            setStatus(updated);
        } catch (err: unknown) {
            toast.error(getErrorMessage(err, 'Could not update fallback setting'));
        } finally {
            setIsSaving(false);
        }
    };

    const handleTest = async () => {
        setIsTesting(true);
        setTestSummary(null);
        try {
            const result = await testUserEgress();
            const text = result.ok
                ? `Connected (${result.latency_ms} ms)`
                : `${result.detail} (${result.latency_ms} ms)`;
            setTestSummary({ ok: result.ok, text });
            if (result.ok) {
                toast.success(text);
            } else {
                toast.error(text);
            }
        } catch (err: unknown) {
            const message = getErrorMessage(err, 'Connection test failed');
            setTestSummary({ ok: false, text: message });
            toast.error(message);
        } finally {
            setIsTesting(false);
        }
    };

    const handleClear = async () => {
        setIsClearing(true);
        setTestSummary(null);
        try {
            const updated = await clearUserEgress();
            setStatus(updated);
            setSelectedMode('auto');
            setProxyInput('');
            setWgInput('');
            setWgFileName(null);
            toast.success('Personal proxy & WireGuard config removed');
        } catch (err: unknown) {
            toast.error(getErrorMessage(err, 'Could not remove personal config'));
        } finally {
            setIsClearing(false);
        }
    };

    return (
        <SettingsGroup title="YouTube routing">
            <SettingRow
                testId="youtube-egress-mode"
                title={<span className="flex items-center gap-1.5"><Globe aria-hidden="true" className="h-3.5 w-3.5 text-neutral-400" />Exit route</span>}
                description={serverExitBadges.length > 0
                    ? 'YouTube loads through the exit closest to your location and switches automatically if a video is geo-blocked. You can also supply your own proxy or WireGuard VPN.'
                    : 'Supply your own proxy or WireGuard VPN for YouTube resolution and geo-block bypass. Credentials and private keys are encrypted on the server and never shown back.'}
            >
                <div className="space-y-3">
                    {serverExitBadges.length > 0 && (
                        <div className="flex flex-wrap items-center gap-1.5 text-xs text-neutral-400">
                            <span>Server pool:</span>
                            {serverExitBadges.map((exit) => (
                                <span
                                    key={exit.id}
                                    className="inline-flex items-center gap-1 rounded-full border border-white/10 bg-white/5 px-2 py-0.5 text-2xs font-medium text-neutral-200"
                                >
                                    {exit.country ?? exit.id} · {exit.label}
                                </span>
                            ))}
                        </div>
                    )}
                    <div role="radiogroup" aria-label="YouTube exit mode" className="inline-flex rounded-lg border border-white/10 bg-white/5 p-0.5">
                        {EGRESS_MODES.map((option) => {
                            const active = selectedMode === option.id;
                            return (
                                <button
                                    key={option.id}
                                    type="button"
                                    role="radio"
                                    aria-checked={active}
                                    disabled={isSaving || status === null}
                                    onClick={() => handleModeSelect(option.id)}
                                    className={cn(
                                        'h-7 rounded-md px-2.5 text-xs font-medium transition-colors',
                                        active
                                            ? 'bg-[color:var(--accent-primary)] on-accent'
                                            : 'text-neutral-300 hover:text-white',
                                    )}
                                >
                                    {option.label}
                                </button>
                            );
                        })}
                    </div>

                    {selectedMode === 'proxy' && (
                        <form onSubmit={handleSaveProxy} className="space-y-2.5 pt-1">
                            {status?.has_proxy && status.proxy_display && (
                                <p className="ui-meta flex items-center gap-1.5 text-neutral-300">
                                    <Shield aria-hidden="true" className="h-3.5 w-3.5 text-neutral-400" />
                                    Saved: <code className="font-mono text-xs">{status.proxy_display}</code>
                                </p>
                            )}
                            <label htmlFor={proxyId} className="sr-only">Proxy URL</label>
                            <div className="flex flex-wrap gap-2">
                                <input
                                    id={proxyId}
                                    type="text"
                                    autoComplete="off"
                                    spellCheck={false}
                                    value={proxyInput}
                                    onChange={(e) => setProxyInput(e.target.value)}
                                    placeholder={status?.has_proxy
                                        ? 'Enter a new proxy URL to replace the saved one'
                                        : 'socks5://user:pass@proxy.example.com:1080'}
                                    className="h-8 min-w-0 flex-1 rounded-lg border border-white/10 bg-white/5 px-3 font-mono text-xs text-white placeholder:text-neutral-500 focus:outline-none"
                                />
                                <button type="submit" disabled={isSaving} className={SETTINGS_PRIMARY_BUTTON}>
                                    {isSaving ? 'Saving…' : 'Save proxy'}
                                </button>
                            </div>
                            <p className="ui-meta">
                                Supports http://, https://, socks5://, and socks5h:// with optional user:pass@. Private or loopback hosts are blocked.
                            </p>
                        </form>
                    )}

                    {selectedMode === 'wireguard' && (
                        <form onSubmit={handleSaveWireGuard} className="space-y-2.5 pt-1">
                            {status?.has_wireguard && status.wireguard_endpoint && (
                                <p className="ui-meta flex flex-wrap items-center gap-1.5 text-neutral-300">
                                    <Shield aria-hidden="true" className="h-3.5 w-3.5 text-neutral-400" />
                                    Saved: <code className="font-mono text-xs">{status.wireguard_endpoint}</code>
                                    {status.wireguard_address && <span>· {status.wireguard_address}</span>}
                                    {status.wireguard_public_key_prefix && <span>· Peer {status.wireguard_public_key_prefix}</span>}
                                </p>
                            )}
                            <div className="flex flex-wrap items-center gap-2">
                                <input
                                    ref={fileInputRef}
                                    type="file"
                                    accept=".conf,text/plain"
                                    onChange={handleFileChange}
                                    className="hidden"
                                />
                                <button
                                    type="button"
                                    onClick={() => fileInputRef.current?.click()}
                                    className={SETTINGS_BUTTON}
                                >
                                    <Upload aria-hidden="true" className="h-3.5 w-3.5" />
                                    {wgFileName ? wgFileName : 'Choose .conf file'}
                                </button>
                                <button type="submit" disabled={isSaving} className={SETTINGS_PRIMARY_BUTTON}>
                                    {isSaving ? 'Saving…' : 'Save WireGuard'}
                                </button>
                            </div>
                            <label htmlFor={wgId} className="sr-only">WireGuard configuration</label>
                            <textarea
                                id={wgId}
                                rows={5}
                                spellCheck={false}
                                value={wgInput}
                                onChange={(e) => setWgInput(e.target.value)}
                                placeholder={status?.has_wireguard
                                    ? 'Upload or paste a new [Interface] / [Peer] WireGuard config to replace the saved one…'
                                    : '[Interface]\nPrivateKey = ...\nAddress = 10.5.0.2/32\n\n[Peer]\nPublicKey = ...\nEndpoint = vpn.example.net:51820\nAllowedIPs = 0.0.0.0/0'}
                                className="w-full rounded-lg border border-white/10 bg-white/5 p-2.5 font-mono text-xs text-white placeholder:text-neutral-500 focus:outline-none"
                            />
                            <p className="ui-meta">
                                Runs in an isolated userspace WireGuard tunnel. Only [Interface] and [Peer] with a public Endpoint are accepted; PrivateKey is encrypted and never returned.
                            </p>
                        </form>
                    )}

                    {(status?.has_proxy || status?.has_wireguard) && (
                        <div className="flex flex-wrap items-center gap-2 pt-1">
                            {status.configured && (
                                <button
                                    type="button"
                                    disabled={isTesting}
                                    onClick={handleTest}
                                    className={SETTINGS_BUTTON}
                                >
                                    {isTesting ? 'Testing…' : 'Test connection'}
                                </button>
                            )}
                            <button
                                type="button"
                                disabled={isClearing}
                                onClick={handleClear}
                                className={SETTINGS_BUTTON}
                            >
                                <Trash2 aria-hidden="true" className="h-3.5 w-3.5" />
                                {isClearing ? 'Removing…' : 'Remove saved config'}
                            </button>
                            {testSummary && (
                                <span className={cn('text-xs', testSummary.ok ? 'text-emerald-400' : 'text-rose-400')}>
                                    {testSummary.text}
                                </span>
                            )}
                        </div>
                    )}
                </div>
            </SettingRow>
            {selectedMode !== 'auto' && serverExitBadges.length > 0 && (
                <SettingRow
                    title="Fall back to server exits"
                    description="If your proxy or WireGuard exit is geo-blocked or unreachable, automatically try the server exit pool."
                    control={(
                        <Switch
                            checked={Boolean(status?.fallback_to_server ?? true)}
                            disabled={isSaving || status === null}
                            onChange={handleFallbackChange}
                            label="Fall back to server exits"
                        />
                    )}
                />
            )}
        </SettingsGroup>
    );
}

function ExtensionGroup({ signedIn }: { signedIn: boolean }) {
    const [token, setToken] = useState<ExtensionToken | null>(null);
    const [isLoading, setIsLoading] = useState(signedIn);
    const [isRegenerating, setIsRegenerating] = useState(false);
    const [copied, setCopied] = useState(false);

    useEffect(() => {
        if (!signedIn) return;
        let cancelled = false;
        getExtensionToken()
            .then((response) => { if (!cancelled) setToken(response.token); })
            .catch((err) => console.error('[Settings] Could not load the extension token:', err))
            .finally(() => { if (!cancelled) setIsLoading(false); });
        return () => { cancelled = true; };
    }, [signedIn]);

    return (
        <SettingsGroup title="Browser extension">
            <SettingRow
                title="Install"
                description="It syncs your cookies from YouTube, Twitch, Kick and other sites every few minutes while your browser is open. Connect this site from the extension's popup."
            >
                <div className="flex flex-wrap gap-2">
                    <ExtensionLink href={EXTENSION_STORE_URL} external primary icon={<ExternalLink aria-hidden="true" className="h-3.5 w-3.5" />}>
                        Chrome Web Store
                    </ExtensionLink>
                    <ExtensionLink href={extensionDownloadUrl('firefox')} download icon={<Download aria-hidden="true" className="h-3.5 w-3.5" />}>
                        Firefox
                    </ExtensionLink>
                    <ExtensionLink href={EXTENSION_SOURCE_URL} external icon={<ExternalLink aria-hidden="true" className="h-3.5 w-3.5" />}>
                        Source
                    </ExtensionLink>
                </div>
            </SettingRow>
            {signedIn && (
                <SettingRow
                    title="API token"
                    description={token?.last_sync_at
                        ? `Last sync ${new Date(token.last_sync_at * 1000).toLocaleString()}${token.sync_count > 0 ? ` · ${token.sync_count} sync${token.sync_count === 1 ? '' : 's'}` : ''}`
                        : 'The extension uses it to sync to your account.'}
                >
                    <div className="flex items-center gap-2">
                        <code className="flex h-8 min-w-0 flex-1 items-center truncate rounded-lg border border-white/10 bg-white/5 px-3 font-mono text-xs text-neutral-300">
                            {isLoading ? 'Loading…' : token ? `${token.id.slice(0, 20)}…` : 'No token'}
                        </code>
                        <button
                            type="button"
                            disabled={!token}
                            title="Copy token"
                            aria-label="Copy the API token to the clipboard"
                            onClick={() => {
                                if (!token) return;
                                navigator.clipboard.writeText(token.id);
                                setCopied(true);
                                setTimeout(() => setCopied(false), COPY_FEEDBACK_DURATION_MS);
                                toast.success('Token copied');
                            }}
                            className={cn(SETTINGS_BUTTON, 'w-8 px-0')}
                        >
                            {copied ? <Check aria-hidden="true" className="h-3.5 w-3.5" /> : <Copy aria-hidden="true" className="h-3.5 w-3.5" />}
                        </button>
                        <button
                            type="button"
                            disabled={isRegenerating}
                            onClick={async () => {
                                setIsRegenerating(true);
                                try {
                                    setToken((await regenerateExtensionToken()).token);
                                    toast.success('Token regenerated. Reconnect the extension.');
                                } catch (err: unknown) {
                                    toast.error(getErrorMessage(err, 'Failed to regenerate'));
                                } finally {
                                    setIsRegenerating(false);
                                }
                            }}
                            className={SETTINGS_BUTTON}
                        >
                            {isRegenerating ? 'Regenerating…' : 'Regenerate'}
                        </button>
                    </div>
                </SettingRow>
            )}
        </SettingsGroup>
    );
}

function ExtensionLink({ href, external, download, primary, icon, children }: {
    href: string; external?: boolean; download?: boolean; primary?: boolean; icon: ReactNode; children: ReactNode;
}) {
    return (
        <a
            href={href}
            {...(external ? { target: '_blank', rel: 'noopener noreferrer' } : {})}
            {...(download ? { download: true } : {})}
            className={primary ? SETTINGS_PRIMARY_BUTTON : SETTINGS_BUTTON}
        >
            {icon}
            {children}
        </a>
    );
}
