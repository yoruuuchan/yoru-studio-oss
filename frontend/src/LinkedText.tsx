import { useMemo, useState } from 'react';

// Read view for the mother project's free-text fields. Two jobs, both of
// them asked for on the 来源信息 row: turn bare http(s) URLs into real
// links, and fold a trailing run of them away so a radar-converted project
// stops eating the whole detail page. A radar delivery joins its URLs with
// "\n" (content_radar/repository.py::create_delivery) and
// studio/projects.py::_inbox_source_info appends that whole block after
// 链接：, so only the first URL carries the prefix and the rest arrive one
// per line.
//
// These URLs reach us from Radar, which scrapes them off the open web, so
// they are hostile input. Links are built as React elements — never an HTML
// string, never dangerouslySetInnerHTML — and only http:// and https://
// ever become an <a>. javascript:, data: and every other scheme stay plain
// text whatever their casing or leading whitespace, because the scanner
// only ever starts a match at a literal http:// or https://.
//
// Everything rendered here is phrasing content (<a>, <button>, <span>), so
// it is valid inside both the <dd> of an .info-list and the <p> of the
// .next-step panel.

// Prose punctuation that ends a sentence far more often than it ends a URL.
const TRAILING_PUNCTUATION = /[.,;:!?)\]}>'"。，、；：！？）】》]+$/;

// Fold from this many trailing links on. One or two long URLs are readable
// where they stand — hiding them would only cost a tap.
const FOLD_FROM = 3;

type Token = { kind: 'text'; value: string } | { kind: 'url'; value: string };

// The scanner already anchors on the scheme; parsing again states the
// invariant right where the href comes from, so no other scheme can reach
// an href even if the pattern is later loosened.
function isHttpUrl(value: string): boolean {
  let parsed: URL;
  try {
    parsed = new URL(value);
  } catch {
    return false;
  }
  return parsed.protocol === 'http:' || parsed.protocol === 'https:';
}

function tokenize(text: string): Token[] {
  const scanner = /https?:\/\/[^\s<>"'`]+/gi;
  const tokens: Token[] = [];
  let cursor = 0;
  for (let match = scanner.exec(text); match !== null; match = scanner.exec(text)) {
    const url = match[0].replace(TRAILING_PUNCTUATION, '');
    if (!isHttpUrl(url)) continue;
    if (match.index > cursor) {
      tokens.push({ kind: 'text', value: text.slice(cursor, match.index) });
    }
    tokens.push({ kind: 'url', value: url });
    cursor = match.index + url.length;
    scanner.lastIndex = cursor;
  }
  if (cursor < text.length) {
    tokens.push({ kind: 'text', value: text.slice(cursor) });
  }
  return tokens;
}

// Start of the trailing run — the last stretch of the value that is nothing
// but links and the whitespace between them. Walking back from the end
// stops at the first real word, which is what keeps 来自收件箱（radar） and
// 第一反应：… on screen: they are short, and they are the context. A URL
// sitting mid-sentence is never folded, because prose follows it.
function trailingLinkStart(tokens: Token[]): number {
  let start = tokens.length;
  while (start > 0) {
    const token = tokens[start - 1];
    if (token.kind !== 'url' && token.value.trim() !== '') break;
    start -= 1;
  }
  // Leading whitespace of the run belongs to the text above it.
  while (start < tokens.length && tokens[start].kind === 'text') start += 1;
  return start;
}

function SourceLink({ url }: { url: string }) {
  return (
    <a
      className="source-link"
      href={url}
      target="_blank"
      rel="noopener noreferrer"
    >
      {url}
    </a>
  );
}

function LinkedText({ text }: { text: string }) {
  const [expanded, setExpanded] = useState(false);

  const { head, folded } = useMemo(() => {
    const tokens = tokenize(text);
    const start = trailingLinkStart(tokens);
    return {
      head: tokens.slice(0, start),
      folded: tokens
        .slice(start)
        .flatMap((token) => (token.kind === 'url' ? [token.value] : [])),
    };
  }, [text]);

  const collapsible = folded.length >= FOLD_FROM;

  return (
    <>
      {head.map((token, index) =>
        token.kind === 'url' ? (
          <SourceLink key={index} url={token.value} />
        ) : (
          token.value
        ),
      )}
      {collapsible && (
        <button
          type="button"
          className="btn link source-links-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((v) => !v)}
        >
          {`${expanded ? '收起' : '展开'} ${folded.length} 条链接`}
        </button>
      )}
      {folded.length > 0 && (!collapsible || expanded) && (
        <span className="source-links">
          {folded.map((url, index) => (
            <SourceLink key={index} url={url} />
          ))}
        </span>
      )}
    </>
  );
}

export default LinkedText;
