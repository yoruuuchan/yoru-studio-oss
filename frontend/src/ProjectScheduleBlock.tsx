// The 「日程」 block on mother / sub detail pages: the mother variant leads
// with the nearest-hard-deadline banner (aggregated across the mother and
// its active subs, PRD 5.2) above the flat event list; both variants offer
// 添加事件 with the owner pre-filled and locked. The list is unfiltered on
// purpose — detail pages see all their own events, including candidates'.

import { useCallback, useEffect, useState } from 'react';
import { Plus } from 'lucide-react';
import { CONFLICT_NOTICE, describeError } from './errors';
import LoadErrorRetry from './LoadErrorRetry';
import { listEvents } from './scheduleApi';
import type { EventListResponse, ScheduleEvent } from './scheduleApi';
import { dLabelOf, eventTimeLabel } from './dateUtils';
import {
  EVENT_STATUS_LABELS,
  EVENT_TYPE_LABELS,
  eventDotColor,
} from './scheduleLabels';
import EventDetailDialog from './EventDetailDialog';
import EventFormDialog from './EventFormDialog';
import type { PresetOwner } from './EventFormDialog';

interface ProjectScheduleBlockProps {
  owner: PresetOwner;
  // 候选子项目：事件存在但不进入日历与倒计时（PRD 2.3）。
  candidateHint?: boolean;
}

function ProjectScheduleBlock({ owner, candidateHint }: ProjectScheduleBlockProps) {
  const [data, setData] = useState<EventListResponse | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [detailId, setDetailId] = useState<number | null>(null);
  const [adding, setAdding] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const reload = useCallback(async () => {
    try {
      const result = await listEvents(
        owner.kind === 'sub' && owner.subId !== undefined
          ? { sub_project_id: owner.subId }
          : { mother_project_id: owner.motherId },
      );
      setData(result);
      setLoadError(null);
    } catch (err) {
      setLoadError(describeError(err, '日程读取失败'));
    }
  }, [owner.kind, owner.motherId, owner.subId]);

  useEffect(() => {
    setData(null);
    void reload();
  }, [reload]);

  const nearestHard = owner.kind === 'mother' ? (data?.nearest_hard ?? null) : null;
  const nearestLabel = nearestHard ? (dLabelOf(nearestHard) ?? '') : '';

  return (
    <section className="block">
      <header className="block-head">
        <p className="eyebrow">schedule · 日程</p>
        <button type="button" className="btn ghost sm" onClick={() => setAdding(true)}>
          <Plus aria-hidden="true" />
          添加事件
        </button>
      </header>

      {nearestHard && (
        <button
          type="button"
          className="nearest-hard"
          onClick={() => setDetailId(nearestHard.id)}
        >
          <span className="badge hard">硬截止</span>
          <span className="nearest-hard-text">
            最近硬截止：{nearestHard.is_overdue ? '已逾期' : nearestLabel}{' '}
            {nearestHard.title}
            {nearestHard.source === 'sub' && `（来自子项目 ${nearestHard.sub_name}）`}
          </span>
        </button>
      )}

      {candidateHint && (
        <p className="detail-extra">候选子项目的事件不进入日历与倒计时。</p>
      )}

      {loadError && (
        <LoadErrorRetry message={loadError} onRetry={() => void reload()} />
      )}
      {notice && <p className="detail-notice">{notice}</p>}

      {data === null ? (
        !loadError && <p className="block-loading">读取中</p>
      ) : data.items.length === 0 ? (
        <p className="block-empty">还没有日程事件。</p>
      ) : (
        <ul className="list">
          {data.items.map((ev) => (
            <EventListRow key={ev.id} ev={ev} onOpen={() => setDetailId(ev.id)} />
          ))}
        </ul>
      )}

      {detailId !== null && (
        <EventDetailDialog
          eventId={detailId}
          onClose={() => setDetailId(null)}
          onChanged={() => void reload()}
        />
      )}

      {adding && (
        <EventFormDialog
          mode="create"
          presetOwner={owner}
          onClose={() => setAdding(false)}
          onDone={() => {
            setAdding(false);
            setNotice(null);
            void reload();
          }}
          onConflict={() => {
            setAdding(false);
            setNotice(CONFLICT_NOTICE);
            void reload();
          }}
        />
      )}
    </section>
  );
}

function EventListRow({ ev, onOpen }: { ev: ScheduleEvent; onOpen: () => void }) {
  const settled = ev.status !== 'planned';
  const dLabel = ev.status === 'planned' ? dLabelOf(ev) : null;
  return (
    <li className="list-row upcoming-row">
      <button type="button" className="sub-open" onClick={onOpen}>
        <span className="sub-meta">
          {ev.is_overdue ? (
            <span className="badge overdue-badge">逾期</span>
          ) : (
            dLabel && <span className="badge d-badge">{dLabel}</span>
          )}
          <span
            className="status-dot"
            style={{ background: eventDotColor(ev) }}
            aria-hidden="true"
          />
          <span className={`list-row-title${settled ? ' settled' : ''}`}>{ev.title}</span>
          {ev.event_type === 'deadline' && ev.is_hard && (
            <span className="badge hard">硬截止</span>
          )}
        </span>
        <span className="list-row-sub">
          {EVENT_TYPE_LABELS[ev.event_type]}
          <span className="sep"> · </span>
          {eventTimeLabel(ev)}
          {settled && (
            <>
              <span className="sep"> · </span>
              {EVENT_STATUS_LABELS[ev.status]}
            </>
          )}
        </span>
      </button>
    </li>
  );
}

export default ProjectScheduleBlock;
