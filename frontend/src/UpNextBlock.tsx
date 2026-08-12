// Overview "UP NEXT" block (PRD 6.2 / 8.2): unread reminders, hard
// deadlines (overdue + 7d), attention (unscheduled / no next step), paused
// projects whose check date arrived, today+near execution/publish, review
// pending. Empty sections don't render; all-empty is one calm line.

import { useCallback, useEffect, useState } from 'react';
import { describeError } from './errors';
import LoadErrorRetry from './LoadErrorRetry';
import { navigate } from './router';
import {
  fetchOverview,
  listNotifications,
  markAllNotificationsRead,
  markNotificationRead,
} from './scheduleApi';
import type {
  Notification,
  NotificationListResponse,
  OverviewResponse,
  PausedCheckRef,
  ScheduleEventEntry,
  SubRef,
} from './scheduleApi';
import { consume as consumePrefetch } from './prefetch';
import { eventDotColor, ownerLabel } from './scheduleLabels';
import { getSubProject } from './projectsApi';
import { timeAgo } from './timeAgo';
import EventDetailDialog from './EventDetailDialog';

function UpNextBlock() {
  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [notifications, setNotifications] = useState<Notification[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [detailId, setDetailId] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);

  const reload = useCallback(async () => {
    // Same handoff pattern OverviewPage uses: App.tsx primes both endpoints
    // in parallel with the session probe, so the first mount picks up
    // in-flight promises. A later reload (event edit, notification read-all)
    // consumes nothing from the slots — they were cleared on first consume —
    // and issues fresh requests as before.
    const primedOverview = consumePrefetch<OverviewResponse>('upnext:overview');
    const primedNotifs =
      consumePrefetch<NotificationListResponse>('upnext:notifications');
    try {
      const [ov, notif] = await Promise.all([
        (async () => {
          if (primedOverview) {
            const settled = await primedOverview;
            if (!settled.ok) throw settled.error;
            return settled.data;
          }
          return fetchOverview();
        })(),
        (async () => {
          if (primedNotifs) {
            const settled = await primedNotifs;
            if (!settled.ok) throw settled.error;
            return settled.data;
          }
          return listNotifications({ unread: true });
        })(),
      ]);
      setOverview(ov);
      setNotifications(notif.items);
      setLoadError(null);
    } catch (err) {
      setLoadError(describeError(err, '读取失败'));
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  async function openNotification(item: Notification) {
    // Open the event first — reading state should never block the look.
    if (item.event_id !== null) setDetailId(item.event_id);
    try {
      await markNotificationRead(item.id);
      setNotifications((prev) => (prev ? prev.filter((n) => n.id !== item.id) : prev));
    } catch {
      // Leave it unread; next reload will tell the truth.
    }
  }

  async function readAll() {
    if (busy) return;
    setBusy(true);
    try {
      await markAllNotificationsRead();
      setNotifications([]);
    } catch (err) {
      setLoadError(describeError(err, '标记失败'));
    } finally {
      setBusy(false);
    }
  }

  function openSub(ref: SubRef) {
    navigate(`#/projects/${ref.mother_id}/subs/${ref.sub_id}`);
  }

  async function openPaused(ref: PausedCheckRef) {
    if (ref.kind === 'mother') {
      navigate(`#/projects/${ref.id}`);
      return;
    }
    // The overview payload has no mother id for paused subs — resolve it so
    // the route (#/projects/:mid/subs/:sid) lands on the right page.
    try {
      const sub = await getSubProject(ref.id);
      navigate(`#/projects/${sub.mother_project_id}/subs/${sub.id}`);
    } catch {
      navigate('#/projects');
    }
  }

  const hasNotifications = (notifications?.length ?? 0) > 0;
  const hard = overview?.hard_deadlines_7d ?? [];
  const unscheduled = overview?.attention.unscheduled ?? [];
  const noNextStep = overview?.attention.no_next_step ?? [];
  const pausedDue = overview?.paused_check_due ?? [];
  const todayNear = overview?.today_near ?? [];
  const reviewPending = overview?.review_pending ?? [];

  const allEmpty =
    overview !== null &&
    !hasNotifications &&
    hard.length === 0 &&
    unscheduled.length === 0 &&
    noNextStep.length === 0 &&
    pausedDue.length === 0 &&
    todayNear.length === 0 &&
    reviewPending.length === 0;

  return (
    <section className="block upnext">
      <header className="block-head">
        <p className="eyebrow">up next · 接下来</p>
      </header>

      {loadError && (
        <LoadErrorRetry message={loadError} onRetry={() => void reload()} />
      )}

      {overview === null || notifications === null ? (
        !loadError && <p className="block-loading">读取中</p>
      ) : allEmpty ? (
        <p className="block-empty">接下来没有安排——挺好。</p>
      ) : (
        <div className="upnext-scroll">
          {hasNotifications && (
            <div className="upnext-group">
              <div className="upnext-group-head">
                <p className="info-group-title">reminders · 提醒</p>
                <button
                  type="button"
                  className="btn link"
                  disabled={busy}
                  onClick={() => void readAll()}
                >
                  全部已读
                </button>
              </div>
              <ul className="list">
                {notifications!.map((item) => (
                  <li key={item.id} className="list-row upnext-row">
                    <button
                      type="button"
                      className="sub-open"
                      onClick={() => void openNotification(item)}
                    >
                      <span className="sub-meta">
                        <span className="status-dot notif-dot" aria-hidden="true" />
                        <span className="list-row-title">{item.title}</span>
                      </span>
                      <span className="list-row-meta">{timeAgo(item.scheduled_for)}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {hard.length > 0 && (
            <div className="upnext-group">
              <p className="info-group-title">hard deadlines · 硬截止</p>
              <ul className="list">
                {hard.map((ev) => (
                  <EventRow key={ev.id} ev={ev} onOpen={() => setDetailId(ev.id)} />
                ))}
              </ul>
            </div>
          )}

          {(unscheduled.length > 0 || noNextStep.length > 0) && (
            <div className="upnext-group">
              <p className="info-group-title">attention · 需要注意</p>
              {unscheduled.length > 0 && (
                <>
                  <p className="upnext-subhead">未排期</p>
                  <ul className="list">
                    {unscheduled.map((ref) => (
                      <SubRow key={ref.sub_id} refItem={ref} onOpen={() => openSub(ref)} />
                    ))}
                  </ul>
                </>
              )}
              {noNextStep.length > 0 && (
                <>
                  <p className="upnext-subhead">缺少下一步</p>
                  <ul className="list">
                    {noNextStep.map((ref) => (
                      <SubRow key={ref.sub_id} refItem={ref} onOpen={() => openSub(ref)} />
                    ))}
                  </ul>
                </>
              )}
            </div>
          )}

          {pausedDue.length > 0 && (
            <div className="upnext-group">
              <p className="info-group-title">check due · 到检查时间</p>
              <ul className="list">
                {pausedDue.map((ref) => (
                  <li key={`${ref.kind}-${ref.id}`} className="list-row upnext-row">
                    <button
                      type="button"
                      className="sub-open"
                      onClick={() => void openPaused(ref)}
                    >
                      <span className="list-row-title">{ref.name}</span>
                      <span className="list-row-sub">
                        暂停中 · 约定检查日 {ref.next_check_at}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {todayNear.length > 0 && (
            <div className="upnext-group">
              <p className="info-group-title">today &amp; near · 今天与近期</p>
              <ul className="list">
                {todayNear.map((ev) => (
                  <EventRow key={ev.id} ev={ev} onOpen={() => setDetailId(ev.id)} />
                ))}
              </ul>
            </div>
          )}

          {reviewPending.length > 0 && (
            <div className="upnext-group">
              <p className="info-group-title">review · 待复盘</p>
              <ul className="list">
                {reviewPending.map((ref) => (
                  <SubRow key={ref.sub_id} refItem={ref} onOpen={() => openSub(ref)} />
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {detailId !== null && (
        <EventDetailDialog
          eventId={detailId}
          onClose={() => setDetailId(null)}
          onChanged={() => void reload()}
        />
      )}
    </section>
  );
}

function EventRow({ ev, onOpen }: { ev: ScheduleEventEntry; onOpen: () => void }) {
  return (
    <li className="list-row upnext-row">
      <button type="button" className="sub-open" onClick={onOpen}>
        <span className="sub-meta">
          {ev.is_overdue ? (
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
        </span>
        <span className="list-row-sub">{ownerLabel(ev.owner)}</span>
      </button>
    </li>
  );
}

function SubRow({ refItem, onOpen }: { refItem: SubRef; onOpen: () => void }) {
  return (
    <li className="list-row upnext-row">
      <button type="button" className="sub-open" onClick={onOpen}>
        <span className="list-row-title">{refItem.name}</span>
        <span className="list-row-sub">{refItem.mother_name}</span>
      </button>
    </li>
  );
}

export default UpNextBlock;
