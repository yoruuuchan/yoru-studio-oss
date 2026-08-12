// #/settings — the settings tab (PRD 7.3). Two real things live here: the
// data export and the read-only backup-status panel (7.2b-2). The theme
// switch is already in the app bar and nothing else on this app is
// configurable, so the page stays this short rather than padding itself out
// with controls that do nothing.

import { useEffect, useState } from 'react';
import { Download, Package } from 'lucide-react';
import { fetchHealth } from './api';
import { shortDateTime } from './dateUtils';
import { describeError } from './errors';
import { createExport, EXPORT_DOWNLOAD_URL } from './exportApi';
import type { ExportSummary } from './exportApi';
import { backupUnknownReason, exportCountLine } from './settingsLabels';
import { fetchBackupStatus } from './systemApi';
import type { BackupStatus } from './systemApi';

// Written for someone who has never heard the word 数据库. Held as one string
// rather than wrapped across JSX text lines: JSX joins those with a space,
// which lands as a visible gap in the middle of a Chinese sentence.
const EXPORT_PROSE =
  '这里会把你记在系统里的东西打包成一个压缩包：所有项目和子项目、日程、执行记录、复盘，' +
  '以及你上传过的图片原件——是原图，不是列表里显示的小图。登录记录和安全日志不在里面，' +
  '这是故意的。它是一份可以自己留着、拿去别处打开的副本，不是用来把系统恢复成现在这样的' +
  '存档，那件事由后台的自动备份负责。';

// The color grammar in one sentence, because she will only look here when
// something already feels off: red = broken, amber = cannot tell. Green never
// appears unless a backup really succeeded — unknown is said as unknown.
const BACKUP_PROSE =
  '后台每天自动备份你的数据。这里只报告备份的近况：看到红字说明备份出了问题，' +
  '黄字说明暂时看不到状态。';

// A local copy of the same three-step shape AttachmentsBlock uses privately,
// with a fourth step: that one describes single uploads and stops at MB,
// while a whole library of originals is plausibly tens of gigabytes and
// 「43201.7MB」 is not a number anyone reads. Copied rather than shared —
// this is only the second consumer.
function humanSize(bytes: number): string {
  if (bytes < 1024) return `${bytes}B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)}KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)}MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)}GB`;
}

function SettingsPage() {
  const [packing, setPacking] = useState(false);
  const [result, setResult] = useState<ExportSummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState<string | null>(null);
  const [backup, setBackup] = useState<BackupStatus | null>(null);
  // Unlike 关于, a failed read here MUST occupy space on screen: this panel
  // exists so a broken backup cannot stay invisible, and a silent fetch
  // failure would be exactly that. Amber "cannot tell", never a fake green.
  const [backupUnavailable, setBackupUnavailable] = useState(false);

  // Only so a bug report can name a version. It is not a setting, and a
  // failure to read it is not worth a word on screen — the block simply does
  // not appear.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const health = await fetchHealth();
        if (!cancelled) setVersion(health.version);
      } catch {
        // Stays null; the 关于 block renders nothing.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const status = await fetchBackupStatus();
        if (!cancelled) setBackup(status);
      } catch {
        if (!cancelled) setBackupUnavailable(true);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  async function onPack() {
    if (packing) return;
    setPacking(true);
    setError(null);
    // Drop any previous result so the panel does not describe last run's
    // archive while this one is still being written.
    setResult(null);
    try {
      setResult(await createExport());
    } catch (err) {
      setError(describeError(err, '打包失败'));
    } finally {
      setPacking(false);
    }
  }

  const countLine = result ? exportCountLine(result.tables) : '';
  const db = backup?.database_backup;
  const cap = backup?.repository_capacity;

  return (
    <>
      <section className="block">
        <header className="block-head">
          <p className="eyebrow">export · 打包一份带走</p>
        </header>

        <p className="settings-prose">{EXPORT_PROSE}</p>

        <button
          type="button"
          className="btn settings-action"
          onClick={() => void onPack()}
          disabled={packing}
        >
          <Package aria-hidden="true" />
          {packing ? '正在打包' : '打包全部数据'}
        </button>

        {error && <p className="composer-error">{error}</p>}

        {/* The server reports nothing at all until the zip is closed, so there
            is no honest progress to draw — one line saying so, replaced by the
            result once it lands. A fake bar here would be a lie about a wait
            we cannot measure. */}
        {packing && (
          <p className="field-hint">数据多的时候要等一会儿，不要关掉这个页面。</p>
        )}

        {result && (
          <div className="export-result">
            {/* bytes is the archive, file_bytes below is the originals inside
                it. Both are worth saying: one is what the download costs her on
                mobile data, the other is what she is getting. */}
            <p className="att-loc export-filename">
              {result.filename} · {humanSize(result.bytes)}
            </p>
            {countLine && <p className="export-line">{countLine}</p>}
            <p className="export-line">
              图片原件 {result.file_count} 张，共 {humanSize(result.file_bytes)}
            </p>
            {/* Above the button, not below it: this changes whether she
                downloads this archive or re-exports, so it has to reach her
                before the control does. */}
            {result.missing_files.length > 0 && (
              <p className="export-warn">
                有 {result.missing_files.length} 个图片文件在服务器上找不到了，导出里没有它们。
              </p>
            )}
            {/* Plain same-origin GET: the cookie rides along and
                Content-Disposition names the file. No auto-download — she taps
                this when she is ready for a large file to start arriving. */}
            <a className="btn settings-action" href={EXPORT_DOWNLOAD_URL}>
              <Download aria-hidden="true" />
              下载
            </a>
          </div>
        )}
      </section>

      <section className="block">
        <header className="block-head">
          <p className="eyebrow">backup · 备份状态</p>
        </header>

        <p className="settings-prose">{BACKUP_PROSE}</p>

        {backupUnavailable && (
          <p className="backup-line warn">状态未知——没能读到备份状态，刷新再试一次。</p>
        )}

        {!backupUnavailable && backup === null && (
          <p className="field-hint">正在读取备份状态。</p>
        )}

        {db &&
          (db.status === 'unknown' ? (
            <p className="backup-line warn">
              {`数据库备份：状态未知——${backupUnknownReason(db.reason)}`}
            </p>
          ) : (
            <p className="backup-line">
              {`数据库备份：${db.created_at ? shortDateTime(db.created_at) : ''} · `}
              <span className={db.status === 'ok' ? 'backup-ok' : 'backup-bad'}>
                {db.status === 'ok' ? '成功' : '失败'}
              </span>
            </p>
          ))}

        {cap &&
          (cap.status === 'unknown' ? (
            <p className="backup-line warn">
              {`备份仓库磁盘：状态未知——${backupUnknownReason(cap.reason)}`}
            </p>
          ) : (
            /* The script already graded the number against its 60/70/80
               thresholds; trust its level. critical = red per 7.2b-1's alarm
               line, the two middle levels get the same amber as unknown. */
            <p
              className={`backup-line${
                cap.level === 'critical' ? ' crit' : cap.level === 'ok' ? '' : ' warn'
              }`}
            >
              {`备份仓库磁盘：已用 ${cap.used_percent}%`}
              {cap.level === 'critical' &&
                `，超过 ${cap.thresholds?.critical ?? 80}% 告警线`}
            </p>
          ))}
      </section>

      <section className="block">
        <header className="block-head">
          <p className="eyebrow">about · 关于</p>
        </header>
        {version !== null && <p className="settings-version">版本 {version}</p>}
        <p className="settings-version">
          <a
            href="https://github.com/yoruuuchan/yoru-studio-oss"
            target="_blank"
            rel="noopener noreferrer"
          >
            源代码 · AGPL-3.0-only
          </a>
        </p>
      </section>
    </>
  );
}

export default SettingsPage;
