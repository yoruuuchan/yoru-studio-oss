// #/schedule — FullCalendar month grid + fuzzy strip + upcoming list with
// batch overdue handling (PRD 5.2 / 5.3). The calendar pulls /api/schedule
// for the visible grid range and refetches on month turns; upcoming pulls
// /api/schedule/upcoming (14/30d). Filters hit the server for the calendar
// and are applied client-side to upcoming (the endpoint has no filters).

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import FullCalendar from '@fullcalendar/react';
import dayGridPlugin from '@fullcalendar/daygrid';
import interactionPlugin from '@fullcalendar/interaction';
import zhCnLocale from '@fullcalendar/core/locales/zh-cn';
import type {
  DatesSetArg,
  EventClickArg,
  EventContentArg,
  EventDropArg,
  EventInput,
} from '@fullcalendar/core';
import { ChevronLeft, ChevronRight, Plus } from 'lucide-react';
import Modal from './Modal';
import { CONFLICT_NOTICE, describeError, isConflict } from './errors';
import {
  batchPostpone,
  batchStatus,
  fetchSchedule,
  fetchUpcoming,
  patchEvent,
} from './scheduleApi';
import type {
  BatchItem,
  BatchResult,
  EventType,
  ScheduleEventEntry,
  TimePayload,
  UpcomingResponse,
} from './scheduleApi';
import { listProjects } from './projectsApi';
import type { ProjectListItem } from './projectsApi';
import {
  eventTimeLabel,
  fuzzyPeriod,
  fuzzyTimeLabel,
  localDateStr,
  shortDateTime,
  toUtcZ,
} from './dateUtils';
import {
  EVENT_TYPE_LABELS,
  EVENT_TYPE_OPTIONS,
  eventDotColor,
  ownerLabel,
} from './scheduleLabels';
import EventDetailDialog from './EventDetailDialog';
import EventFormDialog from './EventFormDialog';
import { TimeFields, emptyTimeDraft, timePayloadFromDraft } from './EventTimeFields';
import type { TimeDraft } from './EventTimeFields';

interface CalRange {
  from: string;
  to: string;
  month: Date; // first day of the displayed month
}

interface PendingDrop {
  ev: ScheduleEventEntry;
  payload: TimePayload;
  revert: () => void;
  oldLabel: string;
  newLabel: string;
}

function SchedulePage() {
  const calRef = useRef<FullCalendar>(null);
  const [range, setRange] = useState<CalRange | null>(null);
  const [entries, setEntries] = useState<ScheduleEventEntry[] | null>(null);
  const [upcoming, setUpcoming] = useState<UpcomingResponse | null>(null);
  const [upDays, setUpDays] = useState<14 | 30>(14);
  const [mothers, setMothers] = useState<ProjectListItem[] | null>(null);
  const [motherFilter, setMotherFilter] = useState<number | ''>('');
  const [typeFilter, setTypeFilter] = useState<EventType | ''>('');
  const [notice, setNotice] = useState<string | null>(null);
  const [detailId, setDetailId] = useState<number | null>(null);
  const [creating, setCreating] = useState(false);
  const [pendingDrop, setPendingDrop] = useState<PendingDrop | null>(null);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [batchDialog, setBatchDialog] = useState<'postpone' | 'missed' | null>(null);
  const [batchBusy, setBatchBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const data = await listProjects();
        if (!cancelled) setMothers(data.items);
      } catch {
        // The filter select degrades to "全部" — the calendar still works.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const reloadCalendar = useCallback(async () => {
    if (!range) return;
    try {
      const data = await fetchSchedule({
        from: range.from,
        to: range.to,
        mother_project_id: motherFilter === '' ? undefined : motherFilter,
        event_type: typeFilter === '' ? undefined : typeFilter,
      });
      setEntries(data.events);
    } catch (err) {
      setNotice(describeError(err, '日程读取失败'));
    }
  }, [range, motherFilter, typeFilter]);

  const reloadUpcoming = useCallback(async () => {
    try {
      const data = await fetchUpcoming(upDays);
      setUpcoming(data);
      // Prune stale selections (events that left the overdue list).
      setSelected((prev) => {
        const alive = new Set(data.overdue.map((e) => e.id));
        const next = new Set([...prev].filter((id) => alive.has(id)));
        return next.size === prev.size ? prev : next;
      });
    } catch (err) {
      setNotice(describeError(err, '近期日程读取失败'));
    }
  }, [upDays]);

  useEffect(() => {
    void reloadCalendar();
  }, [reloadCalendar]);

  useEffect(() => {
    void reloadUpcoming();
  }, [reloadUpcoming]);

  const refreshAll = useCallback(() => {
    void reloadCalendar();
    void reloadUpcoming();
  }, [reloadCalendar, reloadUpcoming]);

  /* -------- calendar data -------- */

  const calEvents = useMemo<EventInput[]>(() => {
    if (!entries) return [];
    return entries
      .filter((ev) => ev.time_mode !== 'fuzzy')
      .map((ev) => ({
        id: String(ev.id),
        title: ev.title,
        start: ev.time_mode === 'datetime' ? ev.starts_at! : ev.local_date!,
        allDay: ev.time_mode === 'all_day',
        editable: ev.status === 'planned' && !ev.is_overdue,
        extendedProps: { ev },
      }));
  }, [entries]);

  // 模糊横栏：the displayed month's fuzzy events (the grid range includes
  // neighbor-month days; keep only periods overlapping the month itself).
  const fuzzyRows = useMemo(() => {
    if (!entries || !range) return [];
    const monthStart = range.month;
    const monthEnd = new Date(monthStart.getFullYear(), monthStart.getMonth() + 1, 0);
    return entries.filter((ev) => {
      if (ev.time_mode !== 'fuzzy' || !ev.fuzzy_type || !ev.fuzzy_anchor) return false;
      const [start, end] = fuzzyPeriod(ev.fuzzy_type, ev.fuzzy_anchor);
      return start <= monthEnd && end >= monthStart;
    });
  }, [entries, range]);

  function onDatesSet(arg: DatesSetArg) {
    const inclusiveEnd = new Date(arg.end);
    inclusiveEnd.setDate(inclusiveEnd.getDate() - 1);
    setRange({
      from: localDateStr(arg.start),
      to: localDateStr(inclusiveEnd),
      month: arg.view.currentStart,
    });
  }

  function onEventClick(arg: EventClickArg) {
    const ev = arg.event.extendedProps.ev as ScheduleEventEntry | undefined;
    if (ev) setDetailId(ev.id);
  }

  const commitDrop = useCallback(
    async (ev: ScheduleEventEntry, payload: TimePayload, revert: () => void) => {
      try {
        await patchEvent(ev.id, { revision: ev.revision, ...payload });
        setNotice(null);
        refreshAll();
      } catch (err) {
        revert();
        if (isConflict(err)) {
          setNotice(CONFLICT_NOTICE);
          refreshAll();
        } else {
          setNotice(describeError(err, '拖拽保存失败'));
        }
      }
    },
    [refreshAll],
  );

  function onEventDrop(info: EventDropArg) {
    const ev = info.event.extendedProps.ev as ScheduleEventEntry | undefined;
    const start = info.event.start;
    if (!ev || !start) {
      info.revert();
      return;
    }
    // datetime keeps its original clock time (FC moves whole days in the
    // month grid); all_day swaps the local date.
    const payload: TimePayload =
      ev.time_mode === 'datetime'
        ? { time_mode: 'datetime', starts_at: toUtcZ(start), timezone: ev.timezone }
        : { time_mode: 'all_day', local_date: localDateStr(start), timezone: ev.timezone };
    const newLabel =
      payload.time_mode === 'datetime'
        ? shortDateTime(payload.starts_at!)
        : `${payload.local_date} 全天`;
    if (ev.event_type === 'deadline' && ev.is_hard) {
      // Hard deadlines never move silently — confirm, revert on cancel.
      setPendingDrop({
        ev,
        payload,
        revert: info.revert,
        oldLabel: eventTimeLabel(ev),
        newLabel,
      });
    } else {
      void commitDrop(ev, payload, info.revert);
    }
  }

  /* -------- upcoming + batch -------- */

  const matchesFilters = useCallback(
    (ev: ScheduleEventEntry) => {
      if (typeFilter !== '' && ev.event_type !== typeFilter) return false;
      if (motherFilter !== '') {
        const mid = ev.owner.kind === 'mother' ? ev.owner.id : ev.owner.mother_id;
        if (mid !== motherFilter) return false;
      }
      return true;
    },
    [typeFilter, motherFilter],
  );

  const overdueRows = useMemo(
    () => (upcoming ? upcoming.overdue.filter(matchesFilters) : []),
    [upcoming, matchesFilters],
  );
  const upcomingRows = useMemo(
    () => (upcoming ? upcoming.upcoming.filter(matchesFilters) : []),
    [upcoming, matchesFilters],
  );
  const upcomingFuzzyRows = useMemo(
    () => (upcoming ? upcoming.fuzzy.filter(matchesFilters) : []),
    [upcoming, matchesFilters],
  );

  function toggleSelected(id: number) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function selectedItems(): BatchItem[] {
    return overdueRows
      .filter((ev) => selected.has(ev.id))
      .map((ev) => ({ id: ev.id, revision: ev.revision }));
  }

  function finishBatch(result: BatchResult) {
    setSelected(new Set());
    setBatchDialog(null);
    setNotice(
      result.failed.length > 0
        ? `${result.ok.length} 条已处理，${result.failed.length} 条未成功，已刷新。`
        : null,
    );
    refreshAll();
  }

  async function runBatchStatus(status: 'cancelled' | 'missed', reason?: string) {
    if (batchBusy) return;
    setBatchBusy(true);
    try {
      finishBatch(
        await batchStatus({
          items: selectedItems(),
          status,
          missed_reason: reason || undefined,
        }),
      );
    } catch (err) {
      setNotice(describeError(err, '批量处理失败'));
    } finally {
      setBatchBusy(false);
    }
  }

  async function runBatchPostpone(draft: TimeDraft) {
    const timePayload = timePayloadFromDraft(draft);
    if (!timePayload || batchBusy) return;
    setBatchBusy(true);
    try {
      finishBatch(await batchPostpone({ items: selectedItems(), ...timePayload }));
    } catch (err) {
      setNotice(describeError(err, '批量顺延失败'));
    } finally {
      setBatchBusy(false);
    }
  }

  /* -------- render -------- */

  const monthTitle = range
    ? `${range.month.getFullYear()}年${range.month.getMonth() + 1}月`
    : '';

  return (
    <>
      <div className="schedule-filters">
        <select
          className="input schedule-mother-select"
          aria-label="按母项目筛选"
          value={motherFilter === '' ? '' : String(motherFilter)}
          onChange={(e) =>
            setMotherFilter(e.target.value === '' ? '' : Number(e.target.value))
          }
        >
          <option value="">全部项目</option>
          {(mothers ?? []).map((m) => (
            <option key={m.id} value={m.id}>
              {m.name}
            </option>
          ))}
        </select>
        <div className="chip-row chip-row-fill" role="group" aria-label="按事件类型筛选">
          <button
            type="button"
            className={`filter-chip${typeFilter === '' ? ' on' : ''}`}
            onClick={() => setTypeFilter('')}
          >
            全部
          </button>
          {EVENT_TYPE_OPTIONS.map((t) => (
            <button
              key={t}
              type="button"
              className={`filter-chip${typeFilter === t ? ' on' : ''}`}
              onClick={() => setTypeFilter(t)}
            >
              {EVENT_TYPE_LABELS[t]}
            </button>
          ))}
        </div>
      </div>

      {notice && <p className="detail-notice">{notice}</p>}

      <div className="schedule-grid">
        <div className="schedule-maincol">
          {fuzzyRows.length > 0 && (
            <section className="block fuzzy-strip">
              <header className="block-head">
                <p className="eyebrow">fuzzy · 本月模糊事项</p>
              </header>
              <ul className="list">
                {fuzzyRows.map((ev) => (
                  <li key={ev.id} className="list-row fuzzy-row">
                    <button
                      type="button"
                      className="sub-open"
                      onClick={() => setDetailId(ev.id)}
                    >
                      <span className="sub-meta">
                        <span className="badge fuzzy-badge">
                          {fuzzyTimeLabel(ev.fuzzy_type!, ev.fuzzy_anchor!)}
                        </span>
                        <span className="list-row-title">{ev.title}</span>
                      </span>
                      <span className="list-row-sub">{ownerLabel(ev.owner)}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          )}

          <section className="block schedule-cal-block">
            <header className="block-head">
              <p className="eyebrow">calendar · 月历</p>
              <button type="button" className="btn sm" onClick={() => setCreating(true)}>
                <Plus aria-hidden="true" />
                新建事件
              </button>
            </header>

            <div className="schedule-toolbar">
              <h2 className="schedule-title">{monthTitle}</h2>
              <div className="schedule-nav">
                <button
                  type="button"
                  className="icon-btn"
                  aria-label="上一个月"
                  onClick={() => calRef.current?.getApi().prev()}
                >
                  <ChevronLeft aria-hidden="true" />
                </button>
                <button
                  type="button"
                  className="btn ghost sm"
                  onClick={() => calRef.current?.getApi().today()}
                >
                  今天
                </button>
                <button
                  type="button"
                  className="icon-btn"
                  aria-label="下一个月"
                  onClick={() => calRef.current?.getApi().next()}
                >
                  <ChevronRight aria-hidden="true" />
                </button>
              </div>
            </div>

            <div className="schedule-cal">
              <FullCalendar
                ref={calRef}
                plugins={[dayGridPlugin, interactionPlugin]}
                initialView="dayGridMonth"
                locale={zhCnLocale}
                headerToolbar={false}
                height="auto"
                fixedWeekCount={false}
                dayMaxEvents={3}
                editable
                eventAllow={(_span, movingEvent) => {
                  const ev = movingEvent?.extendedProps.ev as
                    | ScheduleEventEntry
                    | undefined;
                  // Overdue events cannot be dragged (the backend answers
                  // 409 — postponing from the list is the honest path).
                  return Boolean(ev && ev.status === 'planned' && !ev.is_overdue);
                }}
                events={calEvents}
                eventContent={renderEventChip}
                eventClick={onEventClick}
                eventDrop={onEventDrop}
                datesSet={onDatesSet}
                moreLinkText={(n) => `+${n} 更多`}
              />
            </div>
          </section>
        </div>

        <section className="block schedule-upcoming">
          <header className="block-head">
            <p className="eyebrow">upcoming · 近期日程</p>
            <div className="chip-row" role="group" aria-label="时间窗口">
              {([14, 30] as const).map((d) => (
                <button
                  key={d}
                  type="button"
                  className={`filter-chip${upDays === d ? ' on' : ''}`}
                  onClick={() => setUpDays(d)}
                >
                  {d} 天
                </button>
              ))}
            </div>
          </header>

          {upcoming === null ? (
            <p className="block-loading">读取中</p>
          ) : (
            <>
              {overdueRows.length > 0 && (
                <div className="upcoming-group">
                  <p className="info-group-title overdue-title">overdue · 逾期</p>
                  <ul className="list">
                    {overdueRows.map((ev) => (
                      <li key={ev.id} className="list-row upcoming-row">
                        <label className="check-inline overdue-check">
                          <input
                            type="checkbox"
                            aria-label={`选择「${ev.title}」`}
                            checked={selected.has(ev.id)}
                            onChange={() => toggleSelected(ev.id)}
                          />
                        </label>
                        <UpcomingRowBody
                          ev={ev}
                          overdue
                          onOpen={() => setDetailId(ev.id)}
                        />
                      </li>
                    ))}
                  </ul>

                  {selected.size > 0 && (
                    <div className="batch-bar">
                      <span className="batch-count">已选 {selected.size} 条</span>
                      <div className="batch-actions">
                        <button
                          type="button"
                          className="btn sm"
                          disabled={batchBusy}
                          onClick={() => setBatchDialog('postpone')}
                        >
                          顺延
                        </button>
                        <button
                          type="button"
                          className="btn ghost sm"
                          disabled={batchBusy}
                          onClick={() => setBatchDialog('missed')}
                        >
                          记录错过
                        </button>
                        <button
                          type="button"
                          className="btn ghost sm"
                          disabled={batchBusy}
                          onClick={() => void runBatchStatus('cancelled')}
                        >
                          取消
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              )}

              <div className="upcoming-group">
                {overdueRows.length > 0 && (
                  <p className="info-group-title">next · 接下来</p>
                )}
                {upcomingRows.length === 0 ? (
                  <p className="block-empty">这 {upDays} 天还没有安排。</p>
                ) : (
                  <ul className="list">
                    {upcomingRows.map((ev) => (
                      <li key={ev.id} className="list-row upcoming-row">
                        <UpcomingRowBody ev={ev} onOpen={() => setDetailId(ev.id)} />
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              {upcomingFuzzyRows.length > 0 && (
                <div className="upcoming-group">
                  <p className="info-group-title">fuzzy · 模糊时段</p>
                  <ul className="list">
                    {upcomingFuzzyRows.map((ev) => (
                      <li key={ev.id} className="list-row upcoming-row">
                        <button
                          type="button"
                          className="sub-open"
                          onClick={() => setDetailId(ev.id)}
                        >
                          <span className="sub-meta">
                            <span className="badge fuzzy-badge">
                              {fuzzyTimeLabel(ev.fuzzy_type!, ev.fuzzy_anchor!)}
                            </span>
                            <span className="list-row-title">{ev.title}</span>
                          </span>
                          <span className="list-row-sub">{ownerLabel(ev.owner)}</span>
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </>
          )}
        </section>
      </div>

      {detailId !== null && (
        <EventDetailDialog
          eventId={detailId}
          onClose={() => setDetailId(null)}
          onChanged={refreshAll}
        />
      )}

      {creating && (
        <EventFormDialog
          mode="create"
          onClose={() => setCreating(false)}
          onDone={() => {
            setCreating(false);
            setNotice(null);
            refreshAll();
          }}
          onConflict={() => {
            setCreating(false);
            setNotice(CONFLICT_NOTICE);
            refreshAll();
          }}
        />
      )}

      {pendingDrop && (
        <Modal
          title="移动硬截止"
          onClose={() => {
            pendingDrop.revert();
            setPendingDrop(null);
          }}
        >
          <p className="dialog-text">
            「{pendingDrop.ev.title}」是硬截止。
            <br />
            {pendingDrop.oldLabel} → {pendingDrop.newLabel}
          </p>
          <div className="modal-actions">
            <button
              type="button"
              className="btn ghost"
              onClick={() => {
                pendingDrop.revert();
                setPendingDrop(null);
              }}
            >
              取消
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => {
                const drop = pendingDrop;
                setPendingDrop(null);
                void commitDrop(drop.ev, drop.payload, drop.revert);
              }}
            >
              确认修改
            </button>
          </div>
        </Modal>
      )}

      {batchDialog === 'postpone' && (
        <BatchPostponeDialog
          count={selected.size}
          busy={batchBusy}
          onClose={() => setBatchDialog(null)}
          onSubmit={(draft) => void runBatchPostpone(draft)}
        />
      )}

      {batchDialog === 'missed' && (
        <BatchMissedDialog
          count={selected.size}
          busy={batchBusy}
          onClose={() => setBatchDialog(null)}
          onSubmit={(reason) => void runBatchStatus('missed', reason)}
        />
      )}
    </>
  );
}

/* ---------------- calendar event chip ---------------- */

function renderEventChip(arg: EventContentArg) {
  const ev = arg.event.extendedProps.ev as ScheduleEventEntry | undefined;
  if (!ev) return arg.event.title;
  const classes = ['event-chip'];
  if (ev.status === 'done') classes.push('done');
  if (ev.status === 'missed') classes.push('missed');
  if (ev.is_overdue) classes.push('overdue');
  if (ev.event_type === 'deadline' && ev.is_hard) classes.push('hard');
  return (
    <span className={classes.join(' ')} title={ev.title}>
      <span
        className="event-chip-dot"
        style={{ background: eventDotColor(ev) }}
        aria-hidden="true"
      />
      {arg.timeText && <span className="event-chip-time">{arg.timeText}</span>}
      <span className="event-chip-title">{ev.title}</span>
    </span>
  );
}

/* ---------------- upcoming row ---------------- */

function UpcomingRowBody({
  ev,
  overdue,
  onOpen,
}: {
  ev: ScheduleEventEntry;
  overdue?: boolean;
  onOpen: () => void;
}) {
  return (
    <button type="button" className="sub-open" onClick={onOpen}>
      <span className="sub-meta">
        {overdue ? (
          <span className="badge overdue-badge">逾期</span>
        ) : (
          ev.d_label && <span className="badge d-badge">{ev.d_label}</span>
        )}
        <span
          className="status-dot"
          style={{ background: eventDotColor(ev) }}
          aria-hidden="true"
        />
        <span className="list-row-title">{ev.title}</span>
        {ev.event_type === 'deadline' && ev.is_hard && (
          <span className="badge hard">硬截止</span>
        )}
      </span>
      <span className="list-row-sub">
        {ownerLabel(ev.owner)}
        <span className="sep"> · </span>
        {eventTimeLabel(ev)}
      </span>
    </button>
  );
}

/* ---------------- batch dialogs ---------------- */

function BatchPostponeDialog({
  count,
  busy,
  onClose,
  onSubmit,
}: {
  count: number;
  busy: boolean;
  onClose: () => void;
  onSubmit: (draft: TimeDraft) => void;
}) {
  const [draft, setDraft] = useState<TimeDraft>(emptyTimeDraft);
  const ready = timePayloadFromDraft(draft) !== null;
  return (
    <Modal title="批量顺延" onClose={onClose}>
      <form
        className="dialog-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (ready) onSubmit(draft);
        }}
      >
        <p className="dialog-text">
          所选 {count} 条会各自记为「已顺延」，并统一生成这个新时间的事件。
        </p>
        <TimeFields idPrefix="bp" draft={draft} onChange={setDraft} disabled={busy} />
        <div className="modal-actions">
          <button type="button" className="btn ghost" onClick={onClose} disabled={busy}>
            取消
          </button>
          <button type="submit" className="btn" disabled={busy || !ready}>
            {busy ? '顺延中' : '顺延'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

function BatchMissedDialog({
  count,
  busy,
  onClose,
  onSubmit,
}: {
  count: number;
  busy: boolean;
  onClose: () => void;
  onSubmit: (reason: string) => void;
}) {
  const [reason, setReason] = useState('');
  return (
    <Modal title="记录错过" onClose={onClose}>
      <form
        className="dialog-form"
        onSubmit={(e) => {
          e.preventDefault();
          onSubmit(reason.trim());
        }}
      >
        <p className="dialog-text">所选 {count} 条会记为「已错过」。</p>
        <div className="field">
          <label className="field-label" htmlFor="bm-reason">
            原因（可留空，共用）
          </label>
          <input
            id="bm-reason"
            type="text"
            className="input"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            autoComplete="off"
            disabled={busy}
          />
        </div>
        <div className="modal-actions">
          <button type="button" className="btn ghost" onClick={onClose} disabled={busy}>
            取消
          </button>
          <button type="submit" className="btn" disabled={busy}>
            {busy ? '记录中' : '记录错过'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

export default SchedulePage;
