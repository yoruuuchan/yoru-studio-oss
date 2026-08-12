// Storyboard print view (spec v0.8 §4). Lives outside AppShell — no top tabs,
// no bottom bar, no sidenav — so Ctrl+P (or 「打印 / 存为 PDF」) lands on a
// bare A4-landscape sheet. Reuses the existing session probe: App.tsx already
// gates authentication before mounting this page.
//
// Data: getSubProject + listShots. Both endpoints are the storyboard block's
// day-one wiring, so this page adds no new backend routes — spec §4 makes a
// point of that. The image column uses attachmentThumbUrl → attachmentFileUrl
// fallback, the same pattern as StoryboardBlock's ShotCover.

import { useCallback, useEffect, useState } from 'react';
import { Printer } from 'lucide-react';
import {
  attachmentFileUrl,
  attachmentThumbUrl,
} from './attachmentsApi';
import { describeError } from './errors';
import LoadErrorRetry from './LoadErrorRetry';
import { getSubProject } from './projectsApi';
import type { SubDetail } from './projectsApi';
import { navigate } from './router';
import { listShots } from './storyboardApi';
import type { Shot } from './storyboardApi';
import {
  SHOT_FIELDS,
  SHOT_FIELD_LABELS,
  SHOT_GROUP_LABELS,
  SHOT_STATUS_LABELS,
} from './storyboardLabels';

interface Props {
  subId: number;
}

const SHOOT_FIELDS = SHOT_FIELDS.filter((field) => field.group === 'shoot');
const SCENE_FIELDS = SHOT_FIELDS.filter((field) => field.group === 'scene');

// Local, deliberately not from timefmt / dateUtils: those speak wall clocks in
// tz-aware ways, and the print header just wants a bare 「导出日期 2026-08-12」
// stamped in the viewer's local timezone. Simple pad-two beats a Date.prototype
// method that varies by locale.
function pad(value: number): string {
  return value < 10 ? `0${value}` : String(value);
}

function today(): string {
  const now = new Date();
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

// One cell in the 「拍法」/「现场」 columns: label + value per field, one line
// per field, blank line if the field is empty (spec §4 says "列内分行"). Skip
// empty fields entirely so a shot with only a location does not print three
// empty label lines.
function GroupCell({
  shot,
  fields,
}: {
  shot: Shot;
  fields: typeof SHOOT_FIELDS;
}) {
  const rows = fields
    .map((field) => ({ field, value: shot[field.key] }))
    .filter(
      (row): row is { field: (typeof fields)[number]; value: string } =>
        typeof row.value === 'string' && row.value.trim().length > 0,
    );
  if (rows.length === 0) return null;
  return (
    <div className="sb-print-group">
      {rows.map(({ field, value }) => (
        <div key={field.key} className="sb-print-line">
          <span className="sb-print-key">{field.label}</span>
          <span className="sb-print-value">{value}</span>
        </div>
      ))}
    </div>
  );
}

// Cover thumbnail with the same thumb → file fallback the card view uses. The
// +N badge only appears when there is more than one reference image on the
// shot; spec §4 says "封面缩略图 + N 角标", so N is the extras count above the
// cover, not the total.
function ShotThumbnail({ shot }: { shot: Shot }) {
  const [failed, setFailed] = useState(false);
  if (shot.cover_attachment_id === null) {
    return <div className="sb-print-thumb sb-print-thumb-empty" aria-hidden />;
  }
  const extra = Math.max(0, shot.image_count - 1);
  return (
    <div className="sb-print-thumb">
      <img
        src={
          failed
            ? attachmentFileUrl(shot.cover_attachment_id)
            : attachmentThumbUrl(shot.cover_attachment_id)
        }
        alt=""
        onError={() => {
          if (!failed) setFailed(true);
        }}
      />
      {extra > 0 && <span className="sb-print-badge">+{extra}</span>}
    </div>
  );
}

interface Loaded {
  sub: SubDetail;
  shots: Shot[];
}

function StoryboardPrintPage({ subId }: Props) {
  const [data, setData] = useState<Loaded | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    setLoadError(null);
    try {
      const [sub, listing] = await Promise.all([
        getSubProject(subId),
        listShots(subId),
      ]);
      setData({ sub, shots: listing.items });
    } catch (err) {
      setLoadError(describeError(err, '读取失败'));
    }
  }, [subId]);

  useEffect(() => {
    setData(null);
    void reload();
  }, [reload]);

  const goBackToSub = () => {
    if (data) {
      navigate({
        tab: 'projects',
        motherId: data.sub.mother.id,
        subId: data.sub.id,
      });
    } else {
      navigate({ tab: 'projects' });
    }
  };

  if (loadError) {
    return (
      <div className="sb-print sb-print-shell">
        <LoadErrorRetry message={loadError} onRetry={() => void reload()} />
      </div>
    );
  }

  if (data === null) {
    return (
      <div className="sb-print sb-print-shell">
        <p className="block-loading">读取中</p>
      </div>
    );
  }

  const { sub, shots } = data;
  const date = today();
  const total = shots.length;

  return (
    <div className="sb-print">
      {/* Screen-only toolbar. @media print hides it via .sb-print-tools. */}
      <div className="sb-print-tools">
        <button
          type="button"
          className="btn"
          onClick={() => window.print()}
          data-testid="sb-print-btn"
        >
          <Printer aria-hidden="true" />
          打印 / 存为 PDF
        </button>
        <button
          type="button"
          className="btn ghost"
          onClick={goBackToSub}
        >
          返回子项目
        </button>
      </div>

      <header className="sb-print-header">
        <h1 className="sb-print-title">{sub.name}</h1>
        <p className="sb-print-meta">
          <span>{sub.mother.name}</span>
          <span className="sep"> · </span>
          <span>导出日期 {date}</span>
          <span className="sep"> · </span>
          <span>共 {total} 个镜头</span>
        </p>
      </header>

      {total === 0 ? (
        <p className="sb-print-empty">这个子项目还没有分镜。</p>
      ) : (
        <table className="sb-print-table">
          <thead>
            <tr>
              <th className="sb-print-col-index">序号</th>
              <th className="sb-print-col-thumb">参考图</th>
              <th className="sb-print-col-desc">
                {SHOT_FIELD_LABELS.description}
              </th>
              <th className="sb-print-col-shoot">
                {SHOT_GROUP_LABELS.shoot}
              </th>
              <th className="sb-print-col-scene">
                {SHOT_GROUP_LABELS.scene}
              </th>
              <th className="sb-print-col-status">
                {SHOT_FIELD_LABELS.shot_status}
              </th>
              <th className="sb-print-col-note">
                {SHOT_FIELD_LABELS.field_note}
              </th>
            </tr>
          </thead>
          <tbody>
            {shots.map((shot, index) => (
              <tr key={shot.id}>
                <td className="sb-print-col-index">{index + 1}</td>
                <td className="sb-print-col-thumb">
                  <ShotThumbnail shot={shot} />
                </td>
                <td className="sb-print-col-desc">{shot.description}</td>
                <td className="sb-print-col-shoot">
                  <GroupCell shot={shot} fields={SHOOT_FIELDS} />
                </td>
                <td className="sb-print-col-scene">
                  <GroupCell shot={shot} fields={SCENE_FIELDS} />
                </td>
                <td className="sb-print-col-status">
                  {/* Spec §4: 「状态一律文字显示,包括未拍」——black-and-white
                      paper has no coloured dot to lean on, and on set she
                      specifically wants to see 未拍 rows. */}
                  {SHOT_STATUS_LABELS[shot.shot_status]}
                </td>
                <td className="sb-print-col-note">
                  {shot.field_note ?? ''}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

export default StoryboardPrintPage;
