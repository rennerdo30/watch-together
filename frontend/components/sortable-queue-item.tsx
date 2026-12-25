import React, { useEffect, useRef } from 'react';
import { useSortable } from '@dnd-kit/sortable';
import { CSS } from '@dnd-kit/utilities';
import { Trash2, ListVideo, Pin, Play, Loader2, ExternalLink } from 'lucide-react';

import { displayHost, displayName } from '@/lib/utils';
import { HOVER_PREWARM_DELAY_MS } from '@/lib/constants';
import { entryLength } from '@/lib/queue-length';
import { formatPlaybackTime as formatTime } from '@/lib/room-log';

interface ResolveResponse {
    original_url: string;
    title: string;
    duration?: number;
    thumbnail?: string;
    is_live?: boolean;
    extractor_key?: string;
    pinned?: boolean;
    added_by?: string;
    progress?: number;
    /** Still being resolved by the server; see ResolveResponse.pending. */
    pending?: boolean;
}

const LIVE_BADGE_CLASSES =
    'absolute top-1 left-1 px-1.5 py-0.5 bg-[color:var(--accent-primary)] text-2xs font-semibold on-accent rounded';

/** A row's icon button; bigger where it is pressed with a finger. */
const ROW_ACTION = 'p-1 rounded-lg transition-all [@media(hover:none)]:p-2';
/** Kept out of the way until the row is pointed at. A touch screen cannot point, so there it always shows. */
const HOVER_ACTION = 'opacity-0 group-hover:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100';

/** A row's length, in the corner of its thumbnail as video sites show it. */
function LengthBadge({ seconds }: { seconds: number }) {
    return (
        <span
            data-queue-length
            className="absolute bottom-0.5 right-0.5 px-1 rounded bg-black/80 text-2xs leading-tight ui-numeric font-medium text-white"
        >
            {formatTime(seconds)}
        </span>
    );
}

interface SortableQueueItemProps {
    id: string;
    item: ResolveResponse;
    index: number;
    isActive: boolean;
    isLoading?: boolean;
    /** Seconds watched so far; for the active row this is the live player time. */
    progress?: number;
    onRemove: (index: number) => void;
    onPlay: (index: number) => void;
    onPin?: (index: number) => void;
    /** The pointer has rested on the row for `HOVER_PREWARM_DELAY_MS`. */
    onHoverRest?: (index: number) => void;
    fontSize: number;
}

export function SortableQueueItem({
    id,
    item,
    index,
    isActive,
    isLoading,
    progress,
    onRemove,
    onPlay,
    onPin,
    onHoverRest,
    fontSize
}: SortableQueueItemProps) {
    // A row the server is still resolving has nothing to show or pin yet,
    // and is not dragged: its place is only settled once it resolves. It can
    // still be played (the server resolves on play) or removed.
    const pending = !!item.pending;
    const hoverTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
    const cancelHoverRest = () => {
        if (hoverTimer.current !== null) clearTimeout(hoverTimer.current);
        hoverTimer.current = null;
    };
    useEffect(() => cancelHoverRest, []);
    const startHoverRest = () => {
        cancelHoverRest();
        if (!onHoverRest || pending) return;
        hoverTimer.current = setTimeout(() => {
            hoverTimer.current = null;
            onHoverRest(index);
        }, HOVER_PREWARM_DELAY_MS);
    };

    const {
        attributes,
        listeners,
        setNodeRef,
        transform,
        transition,
        isDragging
    } = useSortable({ id, disabled: pending });

    const style = {
        transform: CSS.Transform.toString(transform),
        transition,
        opacity: isDragging ? 0.4 : 1,
    };

    // Watch progress is only meaningful for a video with a known length; a
    // livestream has no position to return to.
    const duration = entryLength(item) ?? 0;
    const watched = duration > 0
        ? Math.min(Math.max(0, progress ?? item.progress ?? 0), duration)
        : 0;
    const watchedPercent = duration > 0 ? (watched / duration) * 100 : 0;

    return (
        <div
            ref={setNodeRef}
            style={style}
            {...attributes}
            {...listeners}
            data-queue-pending={pending || undefined}
            onPointerEnter={startHoverRest}
            onPointerLeave={cancelHoverRest}
            className={`
                group flex items-center gap-1.5 p-1 rounded-lg border transition-all select-none
                ${isActive
                    ? "bg-white/5 border-white/20"
                    : "bg-transparent border-transparent hover:bg-white/5 hover:border-white/10"
                }
            `}
        >
            {/* Thumbnail */}
            <button
                type="button"
                aria-label={`Play ${item.title}`}
                disabled={isLoading}
                className="on-dark relative w-14 h-9 rounded-lg overflow-hidden bg-neutral-800 shrink-0 cursor-pointer group/thumb"
                onClick={(e) => {
                    e.stopPropagation();
                    if (!isLoading) onPlay(index);
                }}
            >
                {pending ? (
                    <span className="w-full h-full flex items-center justify-center">
                        <Loader2 aria-hidden="true" className="w-4 h-4 text-neutral-400 animate-spin" />
                    </span>
                ) : item.thumbnail ? (
                    <img
                        src={item.thumbnail}
                        alt=""
                        className="w-full h-full object-cover"
                    />
                ) : (
                    <span className="w-full h-full flex items-center justify-center">
                        <ListVideo aria-hidden="true" className="w-4 h-4 text-neutral-500" />
                    </span>
                )}
                {duration > 0 && <LengthBadge seconds={duration} />}
                {/* Play/Load overlay */}
                <span className={`absolute inset-0 bg-black/50 transition-opacity flex items-center justify-center ${isLoading ? 'opacity-100' : 'opacity-0 group-hover/thumb:opacity-100'}`}>
                    {isLoading ? (
                        <Loader2 aria-hidden="true" className="w-4 h-4 text-white animate-spin" />
                    ) : (
                        <Play aria-hidden="true" className="w-4 h-4 text-white fill-white" />
                    )}
                </span>
                {/* Live indicator */}
                {item.is_live && (
                    <span className={LIVE_BADGE_CLASSES}>
                        Live
                    </span>
                )}
                {/* Pin indicator */}
                {item.pinned && (
                    <span className="absolute top-1 right-1">
                        <Pin aria-hidden="true" className="w-2.5 h-2.5 text-amber-400 fill-amber-400" />
                    </span>
                )}
            </button>

            {/* Content - Click to Play */}
            <div
                className="flex-1 min-w-0 cursor-pointer"
                onClick={(e) => {
                    e.stopPropagation();
                    if (!isLoading) onPlay(index);
                }}
            >
                <div className="flex items-start gap-1.5">
                    <p title={item.title} className={`font-medium line-clamp-2 leading-snug ${isActive ? "text-white" : "text-neutral-300 group-hover:text-white"}`}
                        style={{ fontSize: `${fontSize}px` }}>
                        {item.title}
                    </p>
                    {isLoading && <Loader2 className="w-3 h-3 text-white/40 animate-spin shrink-0" />}
                </div>
                <p className="text-xs text-neutral-500 truncate mt-0.5">
                    {pending ? (
                        <span role="status">Resolving…</span>
                    ) : displayHost(item.original_url)}
                    {item.added_by && (
                        <span title={`Added by ${item.added_by}`}> · {displayName(item.added_by)}</span>
                    )}
                </p>
                {duration > 0 && (
                    <div className="mt-1 flex items-center gap-1.5">
                        <div
                            className="h-0.5 flex-1 rounded-full bg-white/10 overflow-hidden"
                            role="progressbar"
                            aria-label={`Watch progress for ${item.title}`}
                            aria-valuemin={0}
                            aria-valuemax={Math.round(duration)}
                            aria-valuenow={Math.round(watched)}
                            title={watched > 0
                                ? `Resumes at ${formatTime(watched)} of ${formatTime(duration)}`
                                : formatTime(duration)}
                        >
                            <div
                                className="h-full rounded-full bg-[color:var(--accent-primary)] transition-[width] duration-500"
                                style={{ width: `${watchedPercent}%` }}
                            />
                        </div>
                        {watched > 0 && (
                            <span className="text-xs ui-numeric text-neutral-500 shrink-0">
                                {formatTime(watched)}
                            </span>
                        )}
                    </div>
                )}
            </div>

            {/* Actions */}
            <div className="flex items-center gap-0.5 shrink-0">
                <a
                    href={item.original_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    // The row itself plays on click and is a drag handle; the
                    // link must do neither.
                    onClick={(e) => e.stopPropagation()}
                    onPointerDown={(e) => e.stopPropagation()}
                    onKeyDown={(e) => e.stopPropagation()}
                    className={`${ROW_ACTION} ${HOVER_ACTION} text-neutral-400 hover:text-white hover:bg-white/10`}
                    title={`Open on ${displayHost(item.original_url)}`}
                    aria-label={`Open ${item.title} on ${displayHost(item.original_url)}`}
                >
                    <ExternalLink aria-hidden="true" className="w-3 h-3" />
                </a>
                {onPin && !pending && (
                    <button
                        type="button"
                        onClick={(e) => {
                            e.stopPropagation();
                            onPin(index);
                        }}
                        className={`${ROW_ACTION} ${item.pinned
                            ? "text-amber-400 bg-amber-500/10"
                            : `${HOVER_ACTION} text-neutral-400 hover:text-amber-400 hover:bg-amber-500/10`
                            }`}
                        title={item.pinned ? "Unpin (won't auto-remove)" : "Pin (won't auto-remove)"}
                        aria-label={item.pinned ? `Unpin ${item.title}` : `Pin ${item.title}`}
                        aria-pressed={Boolean(item.pinned)}
                    >
                        <Pin className={`w-3 h-3 ${item.pinned ? "fill-amber-400" : ""}`} />
                    </button>
                )}
                <button
                    type="button"
                    onClick={(e) => {
                        e.stopPropagation();
                        onRemove(index);
                    }}
                    disabled={isActive || isLoading}
                    className={`${ROW_ACTION} ${isActive
                        ? "opacity-30 cursor-not-allowed text-neutral-600"
                        : `${HOVER_ACTION} text-neutral-400 hover:text-red-400 hover:bg-red-500/10`
                        }`}
                    title={isActive ? "Cannot remove currently playing" : "Remove from queue"}
                    aria-label={`Remove ${item.title} from the queue`}
                >
                    <Trash2 aria-hidden="true" className="w-3 h-3" />
                </button>
            </div>
        </div>
    );
}

// Separate component for DragOverlay (pure visual, no hooks)
export function QueueItemOverlay({ item, isActive, fontSize }: Omit<SortableQueueItemProps, 'id' | 'index' | 'onRemove' | 'onPlay' | 'onPin'>) {
    const length = entryLength(item);
    return (
        <div className={`
             flex items-center gap-1.5 p-1.5 rounded-xl border border-neutral-600 bg-neutral-900 shadow-2xl cursor-grabbing select-none
             ${isActive ? "border-white/30" : ""}
        `}>
            {/* Thumbnail */}
            <div className="on-dark relative w-14 h-9 rounded-lg overflow-hidden bg-neutral-800 shrink-0">
                {item.thumbnail ? (
                    <img
                        src={item.thumbnail}
                        alt=""
                        className="w-full h-full object-cover"
                    />
                ) : (
                    <div className="w-full h-full flex items-center justify-center">
                        <ListVideo className="w-4 h-4 text-neutral-600" />
                    </div>
                )}
                {length !== null && <LengthBadge seconds={length} />}
                {item.is_live && (
                    <div className={LIVE_BADGE_CLASSES}>
                        Live
                    </div>
                )}
                {item.pinned && (
                    <div className="absolute top-1 right-1">
                        <Pin className="w-2.5 h-2.5 text-amber-400 fill-amber-400" />
                    </div>
                )}
            </div>

            <div className="flex-1 min-w-0">
                <p className={`font-medium truncate leading-tight ${isActive ? "text-white" : "text-neutral-200"}`}
                    style={{ fontSize: `${fontSize}px` }}>
                    {item.title}
                </p>
                <p className="text-xs text-neutral-500 truncate mt-0.5">
                    {displayHost(item.original_url)}
                </p>
            </div>
        </div>
    );
}
