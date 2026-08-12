// The 「分镜」 block — the shot list — mounted on the sub detail page only when
// sub_type === 'video' (PRD 7.2 / 6.4). It fetches its own shots and refetches
// after every mutation, exactly like ExecutionRecordsBlock. Two views over the
// same fetched items, 清单 and 故事板, and a shot's 参考图 inside its editor —
// which is what makes the card view a storyboard rather than a list with more
// padding. 现场模式 is 6.5.
// Contract source: src/studio/web/storyboard_routes.py + src/studio/storyboard.py
// + src/studio/attachments.py (the shot mount).

import { Fragment, useCallback, useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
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
  sortableKeyboardCoordinates,
  useSortable,
  verticalListSortingStrategy,
} from '@dnd-kit/sortable';
import { CSS } from '@dnd-kit/utilities';
import {
  Copy,
  Download,
  GripVertical,
  ImageOff,
  ImagePlus,
  Plus,
  Printer,
  Radio,
  Trash2,
} from 'lucide-react';
import { ImageViewerDialog } from './AttachmentsBlock';
import {
  attachmentFileUrl,
  attachmentThumbUrl,
  deleteAttachment,
  listAttachments,
  uploadAttachment,
} from './attachmentsApi';
import type { UploadedAttachment } from './attachmentsApi';
import { ANNOUNCEMENTS, SCREEN_READER_INSTRUCTIONS } from './dndA11y';
import {
  CONFLICT_NOTICE,
  conflictCurrent,
  describeError,
  isConflict,
  isRevisionConflict,
  rebaseOrderedIds,
} from './errors';
import { FIELD_MODE_LABEL } from './fieldLabels';
import LoadErrorRetry from './LoadErrorRetry';
import Modal, { OptionRow } from './Modal';
import type { SubDetail } from './projectsApi';
import { navigate, storyboardPrintHash } from './router';
import {
  copyShot,
  createShot,
  deleteShot,
  getShot,
  listShots,
  patchShot,
  reorderShots,
  storyboardExportUrl,
} from './storyboardApi';
import type { Shot, ShotPatchPayload, ShotStatus } from './storyboardApi';
import {
  SHOT_FIELDS,
  SHOT_FIELD_LABELS,
  SHOT_GROUP_LABELS,
  SHOT_STATUS_DOT,
  SHOT_STATUS_LABELS,
  SHOT_STATUS_OPTIONS,
  SHOT_VIEW_LABELS,
  SHOT_VIEW_OPTIONS,
} from './storyboardLabels';
import type { ShotShortField, ShotView } from './storyboardLabels';

// Kept identical to AttachmentsBlock's: Space starts the keyboard drag so
// Enter stays the activation key of the button the drag handle sits next to.
// Space is also the key dnd-kit's screen-reader instructions announce.
const KEYBOARD_CODES: KeyboardCodes = {
  start: ['Space'],
  cancel: ['Escape'],
  end: ['Space', 'Enter', 'Tab'],
};

const SHOOT_FIELDS = SHOT_FIELDS.filter((field) => field.group === 'shoot');
const SCENE_FIELDS = SHOT_FIELDS.filter((field) => field.group === 'scene');

// Same whitelist the upload endpoint enforces (EXTENSION_FORMATS): bitmaps
// only, no SVG.
const ACCEPT_TYPES = 'image/jpeg,image/png,image/webp,image/gif';

interface Props {
  detail: SubDetail;
}

function StoryboardBlock({ detail }: Props) {
  const subId = detail.id;
  // null = still loading, [] = genuinely empty. The two read differently.
  const [items, setItems] = useState<Shot[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // null = closed, { shotId: null } = create, { shotId: n } = edit.
  const [dialog, setDialog] = useState<{ shotId: number | null } | null>(null);
  const [busy, setBusy] = useState(false);
  // Both views read the same items, so switching is instant and never
  // refetches. Not persisted, on purpose — see SHOT_VIEW_LABELS.
  const [view, setView] = useState<ShotView>('list');
  const [orderConflict, setOrderConflict] = useState<{
    desired: number[];
    server: number[];
  } | null>(null);

  // MouseSensor, not PointerSensor: pointerdown fires before touchstart and
  // DndContext lets only the first sensor claim a gesture, so PointerSensor
  // would swallow touch too and put its 8px rule on a finger. Split in two,
  // the mouse gets the 8px slop that keeps a click a click, and the finger gets
  // the 200ms press-and-hold. Only the handle is draggable here, so these
  // constraints matter less than they do on the image grid — they stay
  // identical to the sibling's on purpose.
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
      const result = await listShots(subId);
      setItems(result.items);
      setLoadError(null);
    } catch (err) {
      setLoadError(describeError(err, '读取失败'));
    }
  }, [subId]);

  useEffect(() => {
    setItems(null);
    setNotice(null);
    void reload();
  }, [reload]);

  // Drop: the new order lands in local state first so the list settles under
  // her finger instead of after the round trip.
  async function onDragEnd(event: DragEndEvent) {
    const { active, over } = event;
    if (busy || !over || active.id === over.id || items === null) return;
    const from = items.findIndex((shot) => shot.id === active.id);
    const to = items.findIndex((shot) => shot.id === over.id);
    if (from < 0 || to < 0) return;
    const reordered = arrayMove(items, from, to);
    const previous = items;
    const expected = previous.map((shot) => shot.id);
    const desired = reordered.map((shot) => shot.id);
    setItems(reordered);
    setNotice(null);
    setOrderConflict(null);
    setBusy(true);
    try {
      await reorderShots(subId, desired, expected);
    } catch (err) {
      const current = conflictCurrent<{ ordered_ids: number[] }>(err);
      if (current) {
        // Keep the local gesture visible until she chooses which order wins.
        setOrderConflict({
          desired: rebaseOrderedIds(desired, current.ordered_ids),
          server: current.ordered_ids,
        });
        setNotice(CONFLICT_NOTICE);
      } else {
        setItems(previous);
        setNotice(describeError(err, '排序失败'));
      }
    } finally {
      setBusy(false);
    }
  }

  async function retryLocalOrder() {
    if (!orderConflict || busy) return;
    setBusy(true);
    try {
      await reorderShots(subId, orderConflict.desired, orderConflict.server);
      setOrderConflict(null);
      setNotice(null);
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
        setNotice(CONFLICT_NOTICE);
      } else {
        setNotice(describeError(err, '排序失败'));
      }
    } finally {
      setBusy(false);
    }
  }

  async function adoptServerOrder() {
    setOrderConflict(null);
    setNotice(null);
    await reload();
  }

  return (
    <section className="block">
      <header className="block-head sb-head">
        <p className="eyebrow">storyboard · 分镜</p>
        <div className="sb-head-actions">
          {/* No shots means nothing to look at either way, so the toggle only
              appears once there is something to toggle — same reasoning as the
              素材 block hiding 最近删除 when the recycle view is empty. */}
          {items !== null && items.length > 0 && (
            <div className="chip-row" role="group" aria-label="视图">
              {SHOT_VIEW_OPTIONS.map((option) => (
                <button
                  key={option}
                  type="button"
                  className={`filter-chip${view === option ? ' on' : ''}`}
                  onClick={() => setView(option)}
                >
                  {SHOT_VIEW_LABELS[option]}
                </button>
              ))}
            </div>
          )}
          {/* 现场模式 (6.5). Same gate as the view toggle: field mode over an
              empty storyboard is a blank page, so the door only exists once
              there is something behind it. */}
          {items !== null && items.length > 0 && (
            <button
              type="button"
              className="btn ghost sm"
              onClick={() =>
                navigate(`#/projects/${detail.mother.id}/subs/${subId}/field`)
              }
            >
              <Radio aria-hidden="true" />
              {FIELD_MODE_LABEL}
            </button>
          )}
          {/* Spec v0.8 §4: 「导出 Excel」+「打印视图」. 0 shots hides both —
              the XLSX would be header-only and the print view would be a
              single 「还没有分镜」 line, neither worth a button. The Excel
              anchor is a same-origin <a href>, deliberately not fetch-into-
              blob (exportApi.ts:53 spells out why); the print link is a hash
              navigation so App.tsx swaps the shell for StoryboardPrintPage. */}
          {items !== null && items.length > 0 && (
            <>
              <a
                className="btn ghost sm"
                href={storyboardExportUrl(subId)}
                data-testid="sb-export-xlsx"
              >
                <Download aria-hidden="true" />
                导出 Excel
              </a>
              <a
                className="btn ghost sm"
                href={storyboardPrintHash(subId)}
                data-testid="sb-print-link"
              >
                <Printer aria-hidden="true" />
                打印视图
              </a>
            </>
          )}
          <button
            type="button"
            className="btn ghost sm"
            onClick={() => setDialog({ shotId: null })}
          >
            <Plus aria-hidden="true" />
            加一个镜头
          </button>
        </div>
      </header>

      {loadError && (
        <LoadErrorRetry message={loadError} onRetry={() => void reload()} busy={busy} />
      )}
      {notice && <p className="composer-error">{notice}</p>}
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

      {items === null ? (
        !loadError && <p className="block-loading">读取中</p>
      ) : items.length === 0 ? (
        <p className="block-empty">
          还没有分镜——想好一个镜头就加一个，只要写画面描述。
        </p>
      ) : view === 'list' ? (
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
            items={items.map((shot) => shot.id)}
            strategy={verticalListSortingStrategy}
          >
            <ul className="list">
              {items.map((shot, index) => (
                <ShotRow
                  key={shot.id}
                  shot={shot}
                  index={index}
                  onOpen={() => setDialog({ shotId: shot.id })}
                />
              ))}
            </ul>
          </SortableContext>
        </DndContext>
      ) : (
        // Server order, same as the list — and no drag wiring: ordering is the
        // 清单 view's job, a drag here would fight tap-to-open, and the number
        // on every card already says what the order is.
        <div className="sb-cards">
          {items.map((shot, index) => (
            <ShotCard
              key={shot.id}
              shot={shot}
              index={index}
              onOpen={() => setDialog({ shotId: shot.id })}
            />
          ))}
        </div>
      )}

      {dialog && (
        <ShotDialog
          subId={subId}
          shotId={dialog.shotId}
          onClose={() => setDialog(null)}
          onDone={() => {
            setDialog(null);
            setNotice(null);
            void reload();
          }}
          reloadList={() => void reload()}
        />
      )}
    </section>
  );
}

/* ---------------- row ---------------- */

// 镜 1, 镜 2, … come from the row's index, never from the server: the number is
// what makes the ordering mean something, and a stored one would go stale the
// moment anything moved.
function ShotRow({
  shot,
  index,
  onOpen,
}: {
  shot: Shot;
  index: number;
  onOpen: () => void;
}) {
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } =
    useSortable({ id: shot.id });
  const meta = SHOOT_FIELDS.filter((field) => shot[field.key]);
  // The status word leads the meta line, because the dot alone asks a 7px
  // colour to answer 「拍了没有」 during a shoot. 未拍 is the one status that does
  // not print: it is the default every shot starts at, so printing it would put
  // a word on every row and its absence is already the signal.
  const showStatus = shot.shot_status !== 'pending';

  return (
    <li
      ref={setNodeRef}
      className={`list-row sb-row${isDragging ? ' dragging' : ''}`}
      style={{ transform: CSS.Transform.toString(transform), transition }}
    >
      <span className="sb-index">镜 {index + 1}</span>
      <span
        className="status-dot sb-dot"
        style={{ background: SHOT_STATUS_DOT[shot.shot_status] }}
        role="img"
        aria-label={SHOT_STATUS_LABELS[shot.shot_status]}
      />
      <button type="button" className="sub-open" onClick={onOpen}>
        <span className="list-row-title sb-clip">{shot.description}</span>
        {(showStatus || meta.length > 0) && (
          <span className="list-row-sub sb-clip">
            {showStatus && (
              <span className="sb-status">
                {SHOT_STATUS_LABELS[shot.shot_status]}
              </span>
            )}
            {meta.map(({ key, label }, position) => (
              <Fragment key={key}>
                {(showStatus || position > 0) && <span className="sep"> · </span>}
                <span className="sb-key">{label}</span>
                {shot[key]}
              </Fragment>
            ))}
          </span>
        )}
      </button>
      {/* Only the handle carries dnd-kit's listeners. The row itself is a
          button that opens the editor, and a whole-row drag would fight that
          tap — a different choice from the image grid, where the tile had no
          better place to put one. */}
      <button
        type="button"
        className="icon-btn compact sb-handle"
        aria-label="拖动排序"
        {...attributes}
        {...listeners}
      >
        <GripVertical aria-hidden="true" />
      </button>
    </li>
  );
}

/* ---------------- card ---------------- */

// The 故事板 view: the same shots the 清单 shows, drawn around their reference
// image. The whole card is the button that opens the editor — nothing else in
// it is clickable, so there is never a question of what a tap will do.
function ShotCard({
  shot,
  index,
  onOpen,
}: {
  shot: Shot;
  index: number;
  onOpen: () => void;
}) {
  const meta = SHOOT_FIELDS.filter((field) => shot[field.key]);
  // Same rule the row uses, and for the same reason: a 7px dot should not have
  // to answer 「拍了没有」 on its own, and frost 未拍 sits close to success 完成
  // at that size. A cover image beside it only makes the dot easier to miss.
  // 未拍 stays unprinted — it is where every shot starts, so its absence is
  // already the signal.
  const showStatus = shot.shot_status !== 'pending';

  return (
    <button type="button" className="sb-card" onClick={onOpen}>
      {shot.cover_attachment_id === null ? (
        <span className="sb-card-cover sb-card-blank">
          <ImageOff aria-hidden="true" />
        </span>
      ) : (
        // Keyed on the id so a new cover starts with a fresh fallback flag.
        <ShotCover key={shot.cover_attachment_id} id={shot.cover_attachment_id} />
      )}
      <span className="sb-card-head">
        <span className="sb-index">镜 {index + 1}</span>
        {/* The dot's accessibility follows the word, because on a card both
            sit inside the same button and its name is read from its contents:
            when the status prints below, the dot is decoration and labelling
            it would announce the status twice. 未拍 never prints, so on a
            pending card the dot is the only thing carrying it. (ShotRow needs
            none of this — its dot sits outside .sub-open.) */}
        <span
          className="status-dot"
          style={{ background: SHOT_STATUS_DOT[shot.shot_status] }}
          {...(showStatus
            ? { 'aria-hidden': true }
            : { role: 'img', 'aria-label': SHOT_STATUS_LABELS[shot.shot_status] })}
        />
      </span>
      <span className="sb-card-desc">{shot.description}</span>
      {(showStatus || meta.length > 0) && (
        <span className="sb-card-meta">
          {showStatus && (
            <span className="sb-status">
              {SHOT_STATUS_LABELS[shot.shot_status]}
            </span>
          )}
          {meta.map(({ key, label }, position) => (
            <Fragment key={key}>
              {/* The guard cannot be position > 0 alone, or the 「·」 between
                  the status word and the first field goes missing. */}
              {(showStatus || position > 0) && <span className="sep"> · </span>}
              <span className="sb-key">{label}</span>
              {shot[key]}
            </Fragment>
          ))}
        </span>
      )}
    </button>
  );
}

// A Shot row carries the cover's id but not its has_thumb, so from here there
// is no way to know whether a thumbnail exists yet: ask for the thumb and let
// onError fall back to the original file, exactly as the PV cover thumb does.
function ShotCover({ id }: { id: number }) {
  const [failed, setFailed] = useState(false);
  return (
    <img
      className="sb-card-cover"
      src={failed ? attachmentFileUrl(id) : attachmentThumbUrl(id)}
      // The card's own text names the shot; an alt here would only repeat it.
      alt=""
      loading="lazy"
      onError={() => {
        if (!failed) setFailed(true);
      }}
    />
  );
}

/* ---------------- the one dialog: create and edit ---------------- */

function ShotDialog({
  subId,
  shotId,
  onClose,
  onDone,
  reloadList,
}: {
  subId: number;
  shotId: number | null;
  onClose: () => void;
  onDone: () => void;
  // Refetches the block's shots without closing this dialog — what an image
  // mutation needs, since onDone would close it.
  reloadList: () => void;
}) {
  const [shot, setShot] = useState<Shot | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);

  const reload = useCallback(async () => {
    // Creating has nothing to read yet; the form starts empty.
    if (shotId === null) return;
    try {
      setShot(await getShot(shotId));
      setLoadError(null);
      return true;
    } catch (err) {
      setLoadError(describeError(err, '读取失败'));
      return false;
    }
  }, [shotId]);

  useEffect(() => {
    void reload();
  }, [reload]);

  async function onCopy() {
    if (!shot || busy) return;
    setBusy(true);
    try {
      await copyShot(shot.id);
      onDone();
    } catch (err) {
      setNotice(describeError(err, '复制失败'));
      setBusy(false);
    }
  }

  async function onDelete() {
    if (!shot || busy) return;
    setBusy(true);
    try {
      await deleteShot(shot.id, shot.revision);
      onDone();
    } catch (err) {
      setConfirming(false);
      if (isConflict(err)) {
        setNotice(CONFLICT_NOTICE);
        await reload();
      } else {
        setNotice(describeError(err, '删除失败'));
      }
      setBusy(false);
    }
  }

  if (shotId !== null && shot === null) {
    return (
      <Modal title="镜头" onClose={onClose}>
        {loadError ? (
          <LoadErrorRetry message={loadError} onRetry={() => void reload()} />
        ) : (
          <p className="block-loading">读取中</p>
        )}
      </Modal>
    );
  }

  return (
    <Modal title={shot ? '镜头' : '加一个镜头'} onClose={onClose}>
      {notice && <p className="detail-notice">{notice}</p>}
      {loadError && (
        <LoadErrorRetry message={loadError} onRetry={() => void reload()} />
      )}

      <ShotForm
        // Keyed on the shot id only — a conflict refetch replaces detail with
        // server truth (the next submit will carry the new revision), but the
        // form stays mounted so her half-typed fields survive.
        key={shot ? `shot-${shot.id}` : 'new'}
        subId={subId}
        shot={shot}
        busy={busy}
        onCancel={onClose}
        onSaved={onDone}
        onConflict={async (current) => {
          setNotice(CONFLICT_NOTICE);
          if (current) {
            setShot(current);
            return;
          }
          if (!(await reload())) {
            throw new Error('服务器版本刷新失败');
          }
        }}
        onImagesChanged={() => {
          // Both copies of the truth. This one feeds the delete confirm's
          // 参考图 count below; the block's feeds the card view's cover. A
          // shot's revision does not move on an image mutation, so the form
          // keeps its key and her half-typed fields survive the refetch.
          void reload();
          reloadList();
        }}
      />

      {shot && !confirming && (
        <div className="subview sb-tail">
          <button
            type="button"
            className="btn ghost"
            disabled={busy}
            onClick={() => void onCopy()}
          >
            <Copy aria-hidden="true" />
            复制这个镜头
          </button>
          <p className="field-hint">
            复制出来的镜头状态回到「未拍」，现场备注不带过去。
          </p>
          <button
            type="button"
            className="btn danger"
            disabled={busy}
            onClick={() => setConfirming(true)}
          >
            <Trash2 aria-hidden="true" />
            删除
          </button>
        </div>
      )}

      {shot && confirming && (
        <div className="subview">
          {/* The images sentence goes between the warning and the question,
              never after it — everything she needs to decide with has to be
              read before she is asked to decide. It prints only when there are
              images; a shot with none reads exactly as it always has.
              delete_shot really does DELETE the attachment rows and unlink the
              files, with no 30-day window, so this is the one chance to say
              so. */}
          <p className="dialog-text">
            删除后不能恢复，分镜没有回收站。
            {shot.image_count > 0 &&
              `这个镜头的 ${shot.image_count} 张参考图也会一起删掉。`}
            确定删除？
          </p>
          <div className="modal-actions">
            <button
              type="button"
              className="btn ghost"
              disabled={busy}
              onClick={() => setConfirming(false)}
            >
              取消
            </button>
            <button
              type="button"
              className="btn danger"
              disabled={busy}
              onClick={() => void onDelete()}
            >
              {busy ? '删除中' : '删除'}
            </button>
          </div>
        </div>
      )}
    </Modal>
  );
}

/* ---------------- the form inside it ---------------- */

// shot === null is the create form: one required field and nothing else, so
// adding a shot never asks her to decide anything she has not decided yet.
export function ShotForm({
  subId,
  shot,
  busy,
  onCancel,
  onSaved,
  onConflict,
  onImagesChanged,
}: {
  subId: number;
  shot: Shot | null;
  busy: boolean;
  onCancel: () => void;
  onSaved: () => void;
  onConflict: (current: Shot | null) => void | Promise<void>;
  onImagesChanged: () => void;
}) {
  const [description, setDescription] = useState(shot?.description ?? '');
  const [status, setStatus] = useState<ShotStatus>(shot?.shot_status ?? 'pending');
  const [fieldNote, setFieldNote] = useState(shot?.field_note ?? '');
  const [values, setValues] = useState<Record<ShotShortField, string>>(() => {
    const init = {} as Record<ShotShortField, string>;
    for (const { key } of SHOT_FIELDS) init[key] = shot?.[key] ?? '';
    return init;
  });
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // An empty description is a 400 from the backend, and it can be changed but
  // never cleared — so submit goes dark instead of letting her hit the error.
  const canSubmit = !submitting && !busy && description.trim().length > 0;
  const disabled = submitting || busy;

  function setValue(key: ShotShortField, value: string) {
    setValues((prev) => ({ ...prev, [key]: value }));
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSubmit) return;
    setSubmitting(true);
    setError(null);
    try {
      if (shot === null) {
        await createShot(subId, { description: description.trim() });
      } else {
        // Full-form semantics: send every field; empty string clears to NULL.
        const payload: ShotPatchPayload = {
          revision: shot.revision,
          description: description.trim(),
          shot_status: status,
          field_note: fieldNote.trim(),
        };
        for (const { key } of SHOT_FIELDS) payload[key] = values[key].trim();
        await patchShot(shot.id, payload);
      }
      onSaved();
    } catch (err) {
      if (isRevisionConflict(err)) {
        try {
          await onConflict(conflictCurrent<Shot>(err));
        } catch (refreshError) {
          setError(
            `${describeError(refreshError, '刷新服务器版本失败')}。` +
              '请关闭后重新打开镜头再试。',
          );
        } finally {
          // The form must never remain locked because the 409 recovery path
          // itself failed. A successful recovery rerenders shot.revision;
          // either way, her local draft remains mounted.
          setSubmitting(false);
        }
        return;
      }
      setError(describeError(err, shot === null ? '添加失败' : '保存失败'));
      setSubmitting(false);
    }
  }

  const shortField = (key: ShotShortField, label: string) => (
    <div className="field" key={key}>
      <label className="field-label" htmlFor={`sb-${key}`}>
        {label}
      </label>
      <input
        id={`sb-${key}`}
        type="text"
        className="input"
        value={values[key]}
        onChange={(e) => setValue(key, e.target.value)}
        autoComplete="off"
        disabled={disabled}
      />
    </div>
  );

  return (
    <form className="dialog-form" onSubmit={onSubmit}>
      {/* 画面 */}
      <div className="field">
        <label className="field-label" htmlFor="sb-description">
          {SHOT_FIELD_LABELS.description}
        </label>
        <textarea
          id="sb-description"
          className="input textarea"
          rows={3}
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          disabled={disabled}
        />
      </div>

      {shot !== null && (
        <>
          {/* 参考图 — right under 画面描述, because a reference image and the
              description are two ways of saying the same thing. */}
          <ShotImages shotId={shot.id} onChanged={onImagesChanged} />

          {/* 拍法 */}
          <p className="info-group-title">{SHOT_GROUP_LABELS.shoot}</p>
          <div className="sb-compact">
            {SHOOT_FIELDS.map(({ key, label }) => shortField(key, label))}
          </div>

          {/* 现场 */}
          <p className="info-group-title">{SHOT_GROUP_LABELS.scene}</p>
          <div className="sb-compact">
            {SCENE_FIELDS.map(({ key, label }) => shortField(key, label))}
          </div>

          {/* 状态 */}
          <div className="field">
            <span className="field-label">{SHOT_FIELD_LABELS.shot_status}</span>
            <div className="option-list">
              {SHOT_STATUS_OPTIONS.map((option) => (
                <OptionRow
                  key={option}
                  selected={status === option}
                  onSelect={() => setStatus(option)}
                  label={SHOT_STATUS_LABELS[option]}
                  disabled={disabled}
                />
              ))}
            </div>
          </div>

          {/* 现场备注 */}
          <div className="field">
            <label className="field-label" htmlFor="sb-field_note">
              {SHOT_FIELD_LABELS.field_note}
            </label>
            <textarea
              id="sb-field_note"
              className="input textarea"
              rows={2}
              value={fieldNote}
              onChange={(e) => setFieldNote(e.target.value)}
              disabled={disabled}
            />
          </div>
        </>
      )}

      {error && <p className="composer-error">{error}</p>}
      <div className="modal-actions">
        <button
          type="button"
          className="btn ghost"
          onClick={onCancel}
          disabled={disabled}
        >
          取消
        </button>
        <button type="submit" className="btn" disabled={!canSubmit}>
          {submitting
            ? shot === null
              ? '添加中'
              : '保存中'
            : shot === null
              ? '添加'
              : '保存'}
        </button>
      </div>
    </form>
  );
}

/* ---------------- 参考图 ---------------- */

// PRD 7.2's 参考图: images mounted on the shot itself. The create form never
// renders this — uploading needs a shot id it does not have yet, and a
// disabled widget on a form she will reopen in two seconds is only noise.
//
// No drag-to-reorder: two or three images per shot have no order worth
// keeping, and the gesture would fight tap-to-view. The backend does support
// reordering this mount; this UI simply never calls it.
function ShotImages({
  shotId,
  onChanged,
}: {
  shotId: number;
  onChanged: () => void;
}) {
  const fileRef = useRef<HTMLInputElement>(null);
  // null = still loading, [] = genuinely empty, same as the block above.
  const [images, setImages] = useState<UploadedAttachment[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [uploading, setUploading] = useState<{
    current: number;
    total: number;
  } | null>(null);
  const [viewerId, setViewerId] = useState<number | null>(null);
  // The armed inline confirm, by attachment id. A nested modal on top of the
  // viewer on top of the shot dialog is three deep and stops being usable.
  const [confirmId, setConfirmId] = useState<number | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [thumbFailed, setThumbFailed] = useState<Set<number>>(new Set());

  const reload = useCallback(async () => {
    try {
      const result = await listAttachments({ kind: 'shot', id: shotId });
      // Only 'uploaded' rows can ever mount on a shot — create_attachment
      // takes no storyboard_shot_id at all — so this narrows the type more
      // than it filters anything out.
      setImages(
        result.items.filter(
          (item): item is UploadedAttachment => item.kind === 'uploaded',
        ),
      );
      setLoadError(null);
    } catch (err) {
      setLoadError(describeError(err, '读取失败'));
    }
  }, [shotId]);

  useEffect(() => {
    void reload();
  }, [reload]);

  async function refreshBoth() {
    await reload();
    onChanged();
  }

  async function onFilesPicked(files: File[]) {
    if (files.length === 0) return;
    setProblem(null);
    const failures: string[] = [];
    for (let index = 0; index < files.length; index += 1) {
      setUploading({ current: index + 1, total: files.length });
      try {
        await uploadAttachment({ kind: 'shot', id: shotId }, files[index]);
      } catch (err) {
        // One failure never interrupts the queue; the reasons are summarized
        // after the last file.
        failures.push(`${files[index].name}：${describeError(err, '上传失败')}`);
      }
    }
    setUploading(null);
    await refreshBoth();
    if (failures.length > 0) {
      setProblem(`${failures.length} 张未上传成功——${failures.join('；')}`);
    }
  }

  async function onDelete(item: UploadedAttachment) {
    setDeleting(true);
    try {
      await deleteAttachment(item.id, item.revision);
      setConfirmId(null);
      setProblem(null);
      await refreshBoth();
    } catch (err) {
      const current = conflictCurrent<UploadedAttachment>(err);
      if (current?.deleted_at) {
        // The other writer already completed the delete.  There is no live
        // row to retry, so close the confirm and make both views honest.
        setConfirmId(null);
        setProblem('参考图已在别处删除，列表已刷新。');
        await refreshBoth();
      } else if (current) {
        // Keep the confirmation armed, but replace its revision snapshot so
        // the explicit retry is based on the server version returned by 409.
        setImages((previous) =>
          previous?.map((image) =>
            image.id === current.id ? current : image,
          ) ?? previous,
        );
        setProblem(CONFLICT_NOTICE);
      } else {
        setProblem(describeError(err, '删除失败'));
      }
    } finally {
      setDeleting(false);
    }
  }

  // Same fallback the 共享素材 grid uses: the thumb when the row says it has
  // one, the original file when it does not — and also when the thumb 404s at
  // runtime, which it does in the window before the tick job generates it.
  function thumbSrc(item: UploadedAttachment): string {
    return item.has_thumb && !thumbFailed.has(item.id)
      ? attachmentThumbUrl(item.id)
      : attachmentFileUrl(item.id);
  }

  const viewerItem =
    viewerId === null
      ? null
      : ((images ?? []).find((item) => item.id === viewerId) ?? null);
  const busy = uploading !== null || deleting;

  return (
    <div className="subview sb-ref">
      <span className="field-label">参考图</span>

      {/* Hidden multi-file input; 加参考图 triggers it. */}
      <input
        ref={fileRef}
        type="file"
        accept={ACCEPT_TYPES}
        multiple
        hidden
        onChange={(e) => {
          // Snapshot before clearing: resetting input.value empties the live
          // FileList the input hands out.
          const picked = Array.from(e.target.files ?? []);
          e.target.value = '';
          void onFilesPicked(picked);
        }}
      />

      {loadError && (
        <LoadErrorRetry message={loadError} onRetry={() => void reload()} busy={busy} />
      )}
      {problem && <p className="composer-error">{problem}</p>}

      {images === null
        ? !loadError && <p className="block-loading">读取中</p>
        : images.length === 0 && <p className="field-hint">还没有参考图。</p>}

      {images !== null && images.length > 0 && (
        <div className="att-grid">
          {images.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`att-tile${
                confirmId === item.id ? ' sb-ref-armed' : ''
              }`}
              onClick={() => setViewerId(item.id)}
            >
              {/* No .att-caption: a shot's reference images carry no caption
                  in this UI, so there is nothing to print under the tile. */}
              <img
                className="att-thumb"
                src={thumbSrc(item)}
                alt={item.original_name}
                loading="lazy"
                onError={() => {
                  if (item.has_thumb && !thumbFailed.has(item.id)) {
                    setThumbFailed((prev) => new Set(prev).add(item.id));
                  }
                }}
              />
            </button>
          ))}
        </div>
      )}

      <button
        type="button"
        className="btn ghost sm"
        disabled={busy}
        onClick={() => fileRef.current?.click()}
      >
        <ImagePlus aria-hidden="true" />
        加参考图
      </button>

      {uploading && (
        <p className="block-loading">
          正在上传 {uploading.current}/{uploading.total}…
        </p>
      )}

      {confirmId !== null && (
        <div className="sb-ref-confirm">
          {/* No 「最近删除」 promise here: the delete is soft server-side, but
              this section has no way back to it, and naming a door that is
              not on this screen is worse than saying nothing. */}
          <p className="dialog-text">删掉这张参考图？</p>
          <div className="modal-actions">
            <button
              type="button"
              className="btn ghost"
              disabled={deleting}
              onClick={() => setConfirmId(null)}
            >
              取消
            </button>
            <button
              type="button"
              className="btn danger"
              disabled={deleting}
              onClick={() => {
                const item = images?.find((image) => image.id === confirmId);
                if (item) void onDelete(item);
              }}
            >
              {deleting ? '删除中' : '删除'}
            </button>
          </div>
        </div>
      )}

      {viewerItem && (
        <ImageViewerDialog
          item={viewerItem}
          onClose={() => setViewerId(null)}
          onDelete={() => {
            setViewerId(null);
            setConfirmId(viewerItem.id);
          }}
        />
      )}
    </div>
  );
}

export default StoryboardBlock;
