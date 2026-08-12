// The 「共享素材」 block, mounted on both the mother detail page and the
// sub detail page. One mixed listing from the backend, presented as a
// drag-orderable image grid (uploaded) + a material list (path_ref /
// external_link / text_note), with an add menu, per-item caption edit + soft
// delete, a 「最近删除」 recycle view (30-day restore) and a full-size viewer.
// Contract source: src/studio/web/attachment_routes.py + attachments.py.

import { useCallback, useEffect, useRef, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import {
  DndContext,
  KeyboardSensor,
  MouseSensor,
  TouchSensor,
  closestCenter,
  useSensor,
  useSensors,
} from '@dnd-kit/core';
import type { DragEndEvent, KeyboardCodes } from '@dnd-kit/core';
import {
  SortableContext,
  arrayMove,
  rectSortingStrategy,
  sortableKeyboardCoordinates,
  useSortable,
} from '@dnd-kit/sortable';
import { CSS } from '@dnd-kit/utilities';
import {
  Download,
  FileText,
  Folder,
  Image,
  ImageUp,
  Link,
  Pencil,
  Plus,
  RotateCcw,
  Trash2,
} from 'lucide-react';
import { ApiError } from './api';
import { ANNOUNCEMENTS, SCREEN_READER_INSTRUCTIONS } from './dndA11y';
import {
  CONFLICT_NOTICE,
  conflictCurrent,
  describeError,
  rebaseOrderedIds,
} from './errors';
import LoadErrorRetry from './LoadErrorRetry';
import Modal from './Modal';
import {
  attachmentDownloadUrl,
  attachmentFileUrl,
  attachmentThumbUrl,
  createMaterial,
  deleteAttachment,
  listAttachments,
  patchAttachment,
  reorderAttachments,
  restoreAttachment,
  uploadAttachment,
} from './attachmentsApi';
import type {
  Attachment,
  AttachmentKind,
  MaterialKind,
  MaterialMount,
  UploadedAttachment,
} from './attachmentsApi';
import { timeAgo } from './timeAgo';

// Locked wording (attachment unit spec).
export const ATTACHMENT_KIND_LABELS: Record<AttachmentKind, string> = {
  uploaded: '图片',
  path_ref: '路径引用',
  external_link: '外部链接',
  text_note: '文本素材',
};

const ACCEPT_TYPES = 'image/jpeg,image/png,image/webp,image/gif';

// A tile is a <button> that opens the viewer, and Enter is that button's own
// activation key — so the keyboard drag starts on Space alone. Space is also
// the key dnd-kit's screen-reader instructions announce, so nothing is lost.
const KEYBOARD_CODES: KeyboardCodes = {
  start: ['Space'],
  cancel: ['Escape'],
  end: ['Space', 'Enter', 'Tab'],
};

// "1920×1080 · 2.4MB" — spec example sets the no-space style.
function humanSize(bytes: number): string {
  if (bytes < 1024) return `${bytes}B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)}KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)}MB`;
}

function itemSummary(item: Attachment): string {
  switch (item.kind) {
    case 'uploaded':
      return item.original_name;
    case 'path_ref':
    case 'external_link':
      return item.location;
    case 'text_note':
      return item.text_content;
  }
}

function ItemIcon({ kind }: { kind: AttachmentKind }) {
  if (kind === 'path_ref') return <Folder aria-hidden="true" />;
  if (kind === 'external_link') return <Link aria-hidden="true" />;
  if (kind === 'text_note') return <FileText aria-hidden="true" />;
  return <Image aria-hidden="true" />;
}

// Upload failures show the backend 400/413 detail verbatim (spec).
function uploadErrorText(err: unknown): string {
  if (err instanceof ApiError && err.detail) return err.detail;
  return describeError(err, '上传失败');
}

type DialogKind = 'menu' | 'path_ref' | 'external_link' | 'text_note' | null;

// MaterialMount, not AttachmentMount: this block offers 路径引用 / 外部链接 /
// 文本素材 alongside the images, and those exist on a project only. A shot's
// 参考图 live in the shot editor instead.
//
// eyebrow is optional: the default names this the shared-material bay it is
// on every project, but a sub_type where the images ARE the work itself (like
// xhs_post — the 9 图 are the post) needs a name that says that. The caller
// picks the wording; the block just renders it.
export const DEFAULT_ATTACHMENTS_EYEBROW: AttachmentsEyebrow = {
  en: 'shared materials',
  zh: '共享素材',
};

export interface AttachmentsEyebrow {
  en: string;
  zh: string;
}

interface Props {
  mount: MaterialMount;
  eyebrow?: AttachmentsEyebrow;
}

function AttachmentsBlock({ mount, eyebrow = DEFAULT_ATTACHMENTS_EYEBROW }: Props) {
  const [items, setItems] = useState<Attachment[] | null>(null);
  const [deletedItems, setDeletedItems] = useState<Attachment[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  // Two calm one-liners: notice (info dot) and problem (error color).
  const [notice, setNotice] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [dialog, setDialog] = useState<DialogKind>(null);
  const [captionTarget, setCaptionTarget] = useState<Attachment | null>(null);
  const [captionConflict, setCaptionConflict] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<Attachment | null>(null);
  const [deleteConflict, setDeleteConflict] = useState(false);
  const [viewerId, setViewerId] = useState<number | null>(null);
  const [showDeleted, setShowDeleted] = useState(false);
  const [expandedNotes, setExpandedNotes] = useState<Set<number>>(new Set());
  const [thumbFailed, setThumbFailed] = useState<Set<number>>(new Set());
  const [uploading, setUploading] = useState<{ current: number; total: number } | null>(
    null,
  );
  const [busy, setBusy] = useState(false);
  const [orderConflict, setOrderConflict] = useState<{
    desired: number[];
    server: number[];
  } | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  // MouseSensor, not PointerSensor: pointerdown fires before touchstart and
  // DndContext lets only the first sensor claim a gesture, so PointerSensor
  // would swallow touch too and put its 8px rule on a finger — every vertical
  // swipe over the grid would become a drag instead of a scroll. Split in two,
  // the mouse gets the 8px slop that keeps a click a click, and the finger gets
  // the 200ms press-and-hold that every photo app uses.
  const sensors = useSensors(
    useSensor(MouseSensor, { activationConstraint: { distance: 8 } }),
    useSensor(TouchSensor, {
      activationConstraint: { delay: 200, tolerance: 8 },
    }),
    useSensor(KeyboardSensor, {
      keyboardCodes: KEYBOARD_CODES,
      coordinateGetter: sortableKeyboardCoordinates,
    }),
  );

  const reload = useCallback(async () => {
    try {
      const [live, recycled] = await Promise.all([
        listAttachments(mount),
        listAttachments(mount, true),
      ]);
      setItems(live.items);
      setDeletedItems(recycled.items);
      setLoadError(null);
    } catch (err) {
      setLoadError(describeError(err, '读取失败'));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mount.kind, mount.id]);

  useEffect(() => {
    setItems(null);
    setNotice(null);
    setProblem(null);
    setShowDeleted(false);
    void reload();
  }, [reload]);

  function flashNotice(text: string) {
    setNotice(text);
    setProblem(null);
    window.setTimeout(() => {
      setNotice((current) => (current === text ? null : current));
    }, 2500);
  }

  /* -------- upload queue: sequential, one calm progress line -------- */

  async function onFilesPicked(files: File[]) {
    if (files.length === 0) return;
    setNotice(null);
    setProblem(null);
    const failures: string[] = [];
    for (let index = 0; index < files.length; index += 1) {
      setUploading({ current: index + 1, total: files.length });
      try {
        await uploadAttachment(mount, files[index]);
      } catch (err) {
        // One failure never interrupts the queue; reasons are summarized
        // after the last file.
        failures.push(`${files[index].name}：${uploadErrorText(err)}`);
      }
    }
    setUploading(null);
    await reload();
    if (failures.length > 0) {
      setProblem(`${failures.length} 张未上传成功——${failures.join('；')}`);
    }
  }

  /* -------- shared mutation helpers -------- */

  async function saveCaption(item: Attachment, caption: string) {
    setBusy(true);
    try {
      await patchAttachment(item.id, { revision: item.revision, caption });
      setCaptionTarget(null);
      setCaptionConflict(false);
      setProblem(null);
      await reload();
    } catch (err) {
      const current = conflictCurrent<Attachment>(err);
      if (current) {
        // Updating the target refreshes only the revision/server snapshot;
        // CaptionDialog's local input stays mounted and unchanged.
        setCaptionTarget(current);
        setCaptionConflict(true);
        setProblem(CONFLICT_NOTICE);
      } else {
        setProblem(describeError(err, '保存失败'));
      }
    } finally {
      setBusy(false);
    }
  }

  async function confirmDelete(item: Attachment) {
    setBusy(true);
    try {
      await deleteAttachment(item.id, item.revision);
      setDeleteTarget(null);
      setDeleteConflict(false);
      if (viewerId === item.id) setViewerId(null);
      setProblem(null);
      await reload();
    } catch (err) {
      const current = conflictCurrent<Attachment>(err);
      if (current) {
        setDeleteTarget(current);
        setDeleteConflict(true);
        setProblem(CONFLICT_NOTICE);
      } else {
        setProblem(describeError(err, '删除失败'));
      }
    } finally {
      setBusy(false);
    }
  }

  async function onRestore(item: Attachment) {
    if (busy) return;
    setBusy(true);
    try {
      await restoreAttachment(item.id);
      setProblem(null);
      await reload();
    } catch (err) {
      // 30-day window elapsed → backend 409; show its wording verbatim.
      if (err instanceof ApiError && err.status === 409 && err.detail) {
        setProblem(err.detail);
        await reload();
      } else {
        setProblem(describeError(err, '恢复失败'));
      }
    } finally {
      setBusy(false);
    }
  }

  async function copyPath(location: string) {
    try {
      await navigator.clipboard.writeText(location);
      flashNotice('已复制');
    } catch {
      setProblem('复制失败');
    }
  }

  // Drop: same shape as the checklist's moveTask, only the new order lands in
  // local state first so the grid settles under her finger instead of after
  // the round trip.
  async function onDragEnd(event: DragEndEvent) {
    const { active, over } = event;
    if (busy || !over || active.id === over.id) return;
    const from = images.findIndex((image) => image.id === active.id);
    const to = images.findIndex((image) => image.id === over.id);
    if (from < 0 || to < 0) return;
    const reordered = arrayMove(images, from, to);
    const previous = items;
    const expected = images.map((image) => image.id);
    const desired = reordered.map((image) => image.id);
    setItems([...reordered, ...materials]);
    setProblem(null);
    setOrderConflict(null);
    setBusy(true);
    try {
      await reorderAttachments(mount, desired, expected);
    } catch (err) {
      const current = conflictCurrent<{ ordered_ids: number[] }>(err);
      if (current) {
        setOrderConflict({
          desired: rebaseOrderedIds(desired, current.ordered_ids),
          server: current.ordered_ids,
        });
        setProblem(CONFLICT_NOTICE);
      } else {
        setItems(previous);
        setProblem(describeError(err, '排序失败'));
      }
    } finally {
      setBusy(false);
    }
  }

  async function retryLocalOrder() {
    if (!orderConflict || busy) return;
    setBusy(true);
    try {
      await reorderAttachments(mount, orderConflict.desired, orderConflict.server);
      setOrderConflict(null);
      setProblem(null);
      await reload();
    } catch (err) {
      const current = conflictCurrent<{ ordered_ids: number[] }>(err);
      if (current) {
        setOrderConflict((value) =>
          value
            ? {
                desired: rebaseOrderedIds(value.desired, current.ordered_ids),
                server: current.ordered_ids,
              }
            : value,
        );
        setProblem(CONFLICT_NOTICE);
      } else {
        setProblem(describeError(err, '排序失败'));
      }
    } finally {
      setBusy(false);
    }
  }

  async function adoptServerOrder() {
    setOrderConflict(null);
    setProblem(null);
    await reload();
  }

  function thumbSrc(item: UploadedAttachment): string {
    return item.has_thumb && !thumbFailed.has(item.id)
      ? attachmentThumbUrl(item.id)
      : attachmentFileUrl(item.id);
  }

  // Thumb 404 (not generated yet, or lost) → fall back to the original file.
  function onThumbFailure(item: UploadedAttachment) {
    if (item.has_thumb && !thumbFailed.has(item.id)) {
      setThumbFailed((prev) => new Set(prev).add(item.id));
    }
  }

  function toggleNote(id: number) {
    setExpandedNotes((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  const images = (items ?? []).filter(
    (item): item is UploadedAttachment => item.kind === 'uploaded',
  );
  const materials = (items ?? []).filter((item) => item.kind !== 'uploaded');
  const viewerItem =
    viewerId === null
      ? null
      : (images.find((item) => item.id === viewerId) ?? null);

  return (
    <section className="block">
      <header className="block-head">
        <p className="eyebrow">{eyebrow.en} · {eyebrow.zh}</p>
        <button
          type="button"
          className="btn ghost sm"
          disabled={uploading !== null}
          onClick={() => setDialog('menu')}
        >
          <Plus aria-hidden="true" />
          添加素材
        </button>
      </header>

      {/* Hidden multi-file input; the add menu triggers it. */}
      <input
        ref={fileRef}
        type="file"
        accept={ACCEPT_TYPES}
        multiple
        hidden
        onChange={(e) => {
          // Snapshot before clearing: resetting input.value empties the
          // live FileList the input hands out.
          const picked = Array.from(e.target.files ?? []);
          e.target.value = '';
          void onFilesPicked(picked);
        }}
      />

      {notice && <p className="detail-notice">{notice}</p>}
      {problem && <p className="composer-error">{problem}</p>}
      {orderConflict && (
        <div className="detail-actions" role="alert">
          <button type="button" className="btn ghost sm" onClick={() => void adoptServerOrder()}>
            采用服务器顺序
          </button>
          <button type="button" className="btn sm" disabled={busy} onClick={() => void retryLocalOrder()}>
            保留本地顺序并重试
          </button>
        </div>
      )}
      {uploading && (
        <p className="block-loading">
          正在上传 {uploading.current}/{uploading.total}…
        </p>
      )}

      {items === null ? (
        loadError ? (
          <LoadErrorRetry message={loadError} onRetry={() => void reload()} />
        ) : (
          <p className="block-loading">读取中</p>
        )
      ) : (
        <>
          {loadError && (
            <LoadErrorRetry
              message={loadError}
              onRetry={() => void reload()}
              busy={busy}
            />
          )}
          {images.length > 1 && (
            <DndContext
              sensors={sensors}
              collisionDetection={closestCenter}
              onDragEnd={(event) => void onDragEnd(event)}
              accessibility={{
                announcements: ANNOUNCEMENTS,
                screenReaderInstructions: SCREEN_READER_INSTRUCTIONS,
              }}
            >
              <SortableContext
                items={images.map((item) => item.id)}
                strategy={rectSortingStrategy}
              >
                <div className="att-grid">
                  {images.map((item) => (
                    <SortableTile
                      key={item.id}
                      item={item}
                      src={thumbSrc(item)}
                      onOpen={() => setViewerId(item.id)}
                      onThumbError={() => onThumbFailure(item)}
                    />
                  ))}
                </div>
              </SortableContext>
            </DndContext>
          )}

          {/* One image has no order to change: plain tiles, no drag wiring. */}
          {images.length === 1 && (
            <div className="att-grid">
              {images.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  className="att-tile"
                  onClick={() => setViewerId(item.id)}
                >
                  <TileFace
                    item={item}
                    src={thumbSrc(item)}
                    onThumbError={() => onThumbFailure(item)}
                  />
                </button>
              ))}
            </div>
          )}

          {materials.length > 0 && (
            <ul className="list">
              {materials.map((item) => (
                <MaterialRow
                  key={item.id}
                  item={item}
                  expanded={item.kind === 'text_note' && expandedNotes.has(item.id)}
                  busy={busy}
                  onToggleNote={() => toggleNote(item.id)}
                  onCopy={() => void copyPath(itemSummary(item))}
                  onEditCaption={() => setCaptionTarget(item)}
                  onDelete={() => setDeleteTarget(item)}
                />
              ))}
            </ul>
          )}

          {images.length === 0 && materials.length === 0 && (
            <p className="block-empty">还没有素材——图片、路径、链接、文本都能放。</p>
          )}

          {deletedItems.length > 0 && (
            <div className="block-footer">
              <button
                type="button"
                className="btn link att-deleted-toggle"
                onClick={() => setShowDeleted((v) => !v)}
              >
                最近删除 {deletedItems.length}
              </button>
            </div>
          )}

          {showDeleted && deletedItems.length > 0 && (
            <ul className="list att-deleted-list">
              {deletedItems.map((item) => (
                <li key={item.id} className="list-row">
                  <span className="att-row-icon deleted" aria-hidden="true">
                    <ItemIcon kind={item.kind} />
                  </span>
                  <div className="list-row-body">
                    <span
                      className={`list-row-title settled att-clip${
                        item.kind === 'uploaded' ? '' : ' att-loc'
                      }`}
                    >
                      {itemSummary(item)}
                    </span>
                    <span className="list-row-meta">
                      {ATTACHMENT_KIND_LABELS[item.kind]}
                      {item.deleted_at && ` · 删除于 ${timeAgo(item.deleted_at)}`}
                    </span>
                  </div>
                  <div className="list-row-actions">
                    <button
                      type="button"
                      className="btn ghost sm"
                      disabled={busy}
                      onClick={() => void onRestore(item)}
                    >
                      <RotateCcw aria-hidden="true" />
                      恢复
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </>
      )}

      {dialog === 'menu' && (
        <AddMenuDialog
          onClose={() => setDialog(null)}
          onPick={(choice) => {
            if (choice === 'upload') {
              setDialog(null);
              fileRef.current?.click();
            } else {
              setDialog(choice);
            }
          }}
        />
      )}

      {(dialog === 'path_ref' ||
        dialog === 'external_link' ||
        dialog === 'text_note') && (
        <MaterialFormDialog
          kind={dialog}
          mount={mount}
          onClose={() => setDialog(null)}
          onDone={() => {
            setDialog(null);
            void reload();
          }}
        />
      )}

      {captionTarget && (
        <CaptionDialog
          item={captionTarget}
          busy={busy}
          conflicted={captionConflict}
          onAdopt={() => {
            setCaptionConflict(false);
            setProblem(null);
          }}
          onClose={() => {
            setCaptionTarget(null);
            setCaptionConflict(false);
          }}
          onSave={(caption) => void saveCaption(captionTarget, caption)}
        />
      )}

      {deleteTarget && (
        <DeleteConfirmDialog
          item={deleteTarget}
          busy={busy}
          conflicted={deleteConflict}
          onClose={() => {
            setDeleteTarget(null);
            setDeleteConflict(false);
          }}
          onConfirm={() => void confirmDelete(deleteTarget)}
        />
      )}

      {viewerItem && (
        <ImageViewerDialog
          item={viewerItem}
          onClose={() => setViewerId(null)}
          onEditCaption={() => setCaptionTarget(viewerItem)}
          onDelete={() => setDeleteTarget(viewerItem)}
        />
      )}
    </section>
  );
}

/* ---------------- image tiles ---------------- */

function TileFace({
  item,
  src,
  onThumbError,
}: {
  item: UploadedAttachment;
  src: string;
  onThumbError: () => void;
}) {
  const label = item.caption ?? item.original_name;
  return (
    <>
      <img
        className="att-thumb"
        src={src}
        alt={label}
        loading="lazy"
        onError={onThumbError}
      />
      <span className="att-caption">{label}</span>
    </>
  );
}

// The tile keeps its own onClick: a sensor only claims the gesture once its
// activation constraint is met, and once it does it swallows the trailing
// click — so a plain click still opens the viewer and a drag never does.
function SortableTile({
  item,
  src,
  onOpen,
  onThumbError,
}: {
  item: UploadedAttachment;
  src: string;
  onOpen: () => void;
  onThumbError: () => void;
}) {
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } =
    useSortable({ id: item.id });
  return (
    <button
      ref={setNodeRef}
      type="button"
      className={`att-tile${isDragging ? ' dragging' : ''}`}
      style={{ transform: CSS.Transform.toString(transform), transition }}
      onClick={onOpen}
      {...attributes}
      {...listeners}
    >
      <TileFace item={item} src={src} onThumbError={onThumbError} />
    </button>
  );
}

/* ---------------- material rows ---------------- */

function MaterialRow({
  item,
  expanded,
  busy,
  onToggleNote,
  onCopy,
  onEditCaption,
  onDelete,
}: {
  item: Attachment;
  expanded: boolean;
  busy: boolean;
  onToggleNote: () => void;
  onCopy: () => void;
  onEditCaption: () => void;
  onDelete: () => void;
}) {
  const caption = item.caption && (
    <span className="list-row-sub att-clip">{item.caption}</span>
  );

  let main: ReactNode;
  if (item.kind === 'external_link') {
    // New tab, no opener handle — the row itself is the anchor.
    main = (
      <a
        className="sub-open"
        href={itemSummary(item)}
        target="_blank"
        rel="noopener"
      >
        <span className="list-row-title att-clip att-loc">{itemSummary(item)}</span>
        {caption}
      </a>
    );
  } else if (item.kind === 'path_ref') {
    main = (
      <button type="button" className="sub-open" onClick={onCopy} title="点击复制路径">
        <span className="list-row-title att-clip att-loc">{itemSummary(item)}</span>
        {caption}
      </button>
    );
  } else {
    main = (
      <button type="button" className="sub-open" onClick={onToggleNote}>
        {expanded ? (
          <span className="att-note-full">{itemSummary(item)}</span>
        ) : (
          <span className="list-row-title att-clip">{itemSummary(item)}</span>
        )}
        {caption}
      </button>
    );
  }

  return (
    <li className="list-row">
      <span
        className="att-row-icon"
        aria-label={ATTACHMENT_KIND_LABELS[item.kind]}
        role="img"
      >
        <ItemIcon kind={item.kind} />
      </span>
      {main}
      <div className="list-row-actions">
        <button
          type="button"
          className="icon-btn compact"
          aria-label="修改说明"
          disabled={busy}
          onClick={onEditCaption}
        >
          <Pencil aria-hidden="true" />
        </button>
        <button
          type="button"
          className="icon-btn compact"
          aria-label="删除"
          disabled={busy}
          onClick={onDelete}
        >
          <Trash2 aria-hidden="true" />
        </button>
      </div>
    </li>
  );
}

/* ---------------- add menu ---------------- */

function AddMenuDialog({
  onClose,
  onPick,
}: {
  onClose: () => void;
  onPick: (choice: 'upload' | MaterialKind) => void;
}) {
  const entries: { key: 'upload' | MaterialKind; label: string; icon: ReactNode }[] = [
    { key: 'upload', label: '上传图片', icon: <ImageUp aria-hidden="true" /> },
    { key: 'path_ref', label: '记录路径', icon: <Folder aria-hidden="true" /> },
    { key: 'external_link', label: '外部链接', icon: <Link aria-hidden="true" /> },
    { key: 'text_note', label: '文本素材', icon: <FileText aria-hidden="true" /> },
  ];
  return (
    <Modal title="添加素材" onClose={onClose}>
      <div className="option-list">
        {entries.map(({ key, label, icon }) => (
          <button
            key={key}
            type="button"
            className="option-row att-menu-row"
            onClick={() => onPick(key)}
          >
            {icon}
            <span className="option-label">{label}</span>
          </button>
        ))}
      </div>
    </Modal>
  );
}

/* ---------------- non-file material forms ---------------- */

const FORM_COPY: Record<
  MaterialKind,
  { title: string; label: string; placeholder?: string }
> = {
  path_ref: {
    title: '记录路径',
    label: '路径',
    placeholder: '本地或网盘路径，仅作记录',
  },
  external_link: { title: '外部链接', label: '链接', placeholder: 'https://' },
  text_note: { title: '文本素材', label: '内容' },
};

function MaterialFormDialog({
  kind,
  mount,
  onClose,
  onDone,
}: {
  kind: MaterialKind;
  mount: MaterialMount;
  onClose: () => void;
  onDone: () => void;
}) {
  const [value, setValue] = useState('');
  const [caption, setCaption] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const copy = FORM_COPY[kind];
  const canSubmit = !submitting && value.trim().length > 0;

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSubmit) return;
    const cleaned = value.trim();
    // Front-end precheck mirrors the backend rule so the message is instant.
    if (
      kind === 'external_link' &&
      !cleaned.startsWith('http://') &&
      !cleaned.startsWith('https://')
    ) {
      setError('链接需以 http:// 或 https:// 开头');
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      await createMaterial(mount, {
        kind,
        location: kind === 'text_note' ? undefined : cleaned,
        text_content: kind === 'text_note' ? cleaned : undefined,
        caption: caption.trim() || undefined,
      });
      onDone();
    } catch (err) {
      setError(describeError(err, '添加失败'));
      setSubmitting(false);
    }
  }

  return (
    <Modal title={copy.title} onClose={onClose}>
      <form className="dialog-form" onSubmit={onSubmit}>
        <div className="field">
          <label className="field-label" htmlFor="att-material-value">
            {copy.label}
          </label>
          {kind === 'text_note' ? (
            <textarea
              id="att-material-value"
              className="input textarea"
              rows={4}
              value={value}
              onChange={(e) => setValue(e.target.value)}
              disabled={submitting}
            />
          ) : (
            <input
              id="att-material-value"
              type="text"
              className="input"
              placeholder={copy.placeholder}
              value={value}
              onChange={(e) => setValue(e.target.value)}
              maxLength={2000}
              autoComplete="off"
              disabled={submitting}
            />
          )}
        </div>
        <div className="field">
          <label className="field-label" htmlFor="att-material-caption">
            说明（可留空）
          </label>
          <input
            id="att-material-caption"
            type="text"
            className="input"
            value={caption}
            onChange={(e) => setCaption(e.target.value)}
            maxLength={2000}
            autoComplete="off"
            disabled={submitting}
          />
        </div>
        {error && <p className="composer-error">{error}</p>}
        <div className="modal-actions">
          <button type="button" className="btn ghost" onClick={onClose} disabled={submitting}>
            取消
          </button>
          <button type="submit" className="btn" disabled={!canSubmit}>
            {submitting ? '添加中' : '添加'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

/* ---------------- caption edit ---------------- */

function CaptionDialog({
  item,
  busy,
  conflicted,
  onAdopt,
  onClose,
  onSave,
}: {
  item: Attachment;
  busy: boolean;
  conflicted: boolean;
  onAdopt: () => void;
  onClose: () => void;
  onSave: (caption: string) => void;
}) {
  const [caption, setCaption] = useState(item.caption ?? '');
  return (
    <Modal title="修改说明" onClose={onClose}>
      <form
        className="dialog-form"
        onSubmit={(e) => {
          e.preventDefault();
          // Empty clears the caption (backend: '' → NULL).
          onSave(caption.trim());
        }}
      >
        <div className="field">
          <label className="field-label" htmlFor="att-caption">
            说明（留空即清除）
          </label>
          <input
            id="att-caption"
            type="text"
            className="input"
            value={caption}
            onChange={(e) => setCaption(e.target.value)}
            maxLength={2000}
            autoComplete="off"
            disabled={busy}
          />
        </div>
        {conflicted && (
          <div className="detail-notice" role="alert">
            <p>服务器版本已刷新，本地说明仍保留。</p>
            <button
              type="button"
              className="btn ghost sm"
              onClick={() => {
                setCaption(item.caption ?? '');
                onAdopt();
              }}
            >
              采用服务器说明
            </button>
          </div>
        )}
        <div className="modal-actions">
          <button type="button" className="btn ghost" onClick={onClose} disabled={busy}>
            取消
          </button>
          <button type="submit" className="btn" disabled={busy}>
            {busy ? '保存中' : conflicted ? '保留本地说明并重试' : '保存'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

/* ---------------- delete confirm ---------------- */

function DeleteConfirmDialog({
  item,
  busy,
  conflicted,
  onClose,
  onConfirm,
}: {
  item: Attachment;
  busy: boolean;
  conflicted: boolean;
  onClose: () => void;
  onConfirm: () => void;
}) {
  return (
    <Modal title={`删除${ATTACHMENT_KIND_LABELS[item.kind]}`} onClose={onClose}>
      <p className="dialog-text">删除后 30 天内可在「最近删除」恢复。</p>
      {conflicted && (
        <p className="composer-error" role="alert">
          服务器版本已刷新；请确认后使用新版本重试删除，或取消保留。
        </p>
      )}
      <div className="modal-actions">
        <button type="button" className="btn ghost" onClick={onClose} disabled={busy}>
          取消
        </button>
        <button
          type="button"
          className="btn danger"
          disabled={busy}
          onClick={onConfirm}
        >
          {busy ? '删除中' : conflicted ? '使用服务器版本重试删除' : '删除'}
        </button>
      </div>
    </Modal>
  );
}

/* ---------------- full-size viewer ---------------- */

// Exported for StoryboardBlock's 参考图 section, which needs exactly this and
// captures none of this block's state — its props are its whole dependency
// set. It stays here rather than moving to a file of its own: two consumers is
// not enough reason to move code, and humanSize below stays file-private
// because of it. 6.5 may be the third consumer that justifies extracting it.
//
// onEditCaption is optional because a shot's reference images carry no
// caption in this UI, and a 改说明 button that opens nothing is worse than no
// button. Omitting it hides that one action; everything else is unchanged.
export function ImageViewerDialog({
  item,
  onClose,
  onEditCaption,
  onDelete,
}: {
  item: UploadedAttachment;
  onClose: () => void;
  onEditCaption?: () => void;
  onDelete: () => void;
}) {
  const dims =
    item.image_width !== null && item.image_height !== null
      ? `${item.image_width}×${item.image_height} · `
      : '';
  return (
    <Modal title="查看图片" onClose={onClose} className="modal-wide">
      <div className="att-viewer">
        <img
          className="att-viewer-img"
          src={attachmentFileUrl(item.id)}
          alt={item.caption ?? item.original_name}
        />
        {item.caption && <p className="dialog-text">{item.caption}</p>}
        <p className="att-viewer-meta">
          {item.original_name} · {dims}
          {humanSize(item.byte_size)}
        </p>
        <div className="modal-actions att-viewer-actions">
          <a
            className="btn ghost sm"
            href={attachmentDownloadUrl(item.id)}
            download={item.original_name}
          >
            <Download aria-hidden="true" />
            下载
          </a>
          {onEditCaption && (
            <button type="button" className="btn ghost sm" onClick={onEditCaption}>
              <Pencil aria-hidden="true" />
              改说明
            </button>
          )}
          <button type="button" className="btn ghost sm" onClick={onDelete}>
            <Trash2 aria-hidden="true" />
            删除
          </button>
        </div>
      </div>
    </Modal>
  );
}

export default AttachmentsBlock;
