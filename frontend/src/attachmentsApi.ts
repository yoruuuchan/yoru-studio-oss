// Typed wrappers over the attachment endpoints. The single source of truth
// for these shapes is src/studio/web/attachment_routes.py +
// src/studio/attachments.py; same pattern as projectsApi.ts — shapes here,
// fetch/CSRF plumbing in api.ts.

import { apiGet, apiPatch, apiPost, apiUpload } from './api';

export type AttachmentKind =
  | 'uploaded'
  | 'path_ref'
  | 'external_link'
  | 'text_note';

// Exactly one of mother / sub / shot per attachment (the XOR _resolve_mount
// enforces server-side). Three object types rather than one interface with a
// union-typed kind: only a discriminated union can have a member excluded by
// type, which is what keeps a shot out of createMaterial below.
export type AttachmentMount =
  | { kind: 'mother'; id: number }
  | { kind: 'sub'; id: number }
  | { kind: 'shot'; id: number };

// The two mounts that can carry a JSON material. A shot cannot: PRD 7.2 asks a
// shot for 参考图, not 参考素材, and it already has field_note for prose — so
// attachments.create_attachment takes no storyboard_shot_id at all and answers
// 400. Excluding it here makes that refusal a compile error instead.
export type MaterialMount = Exclude<AttachmentMount, { kind: 'shot' }>;

interface AttachmentBase {
  id: number;
  role: string;
  caption: string | null;
  sort_order: number;
  revision: number;
  created_at: string;
  mount: AttachmentMount;
  // Present only on rows in the recycle view (deleted=1 listing).
  deleted_at?: string;
}

export interface UploadedAttachment extends AttachmentBase {
  kind: 'uploaded';
  original_name: string;
  byte_size: number;
  mime_type: string;
  image_width: number | null;
  image_height: number | null;
  // Boolean only — storage paths never leave the server.
  has_thumb: boolean;
}

export interface PathRefAttachment extends AttachmentBase {
  kind: 'path_ref';
  location: string;
}

export interface ExternalLinkAttachment extends AttachmentBase {
  kind: 'external_link';
  location: string;
}

export interface TextNoteAttachment extends AttachmentBase {
  kind: 'text_note';
  text_content: string;
}

export type Attachment =
  | UploadedAttachment
  | PathRefAttachment
  | ExternalLinkAttachment
  | TextNoteAttachment;

export interface AttachmentListResponse {
  items: Attachment[];
}

/* ---------------- file URL helpers ----------------
   Relative paths on purpose: same-origin, so the session cookie rides
   along for <img src> / <a href> without any fetch plumbing. */

export function attachmentFileUrl(id: number): string {
  return `/api/attachments/${id}/file`;
}

export function attachmentThumbUrl(id: number): string {
  return `/api/attachments/${id}/thumb`;
}

export function attachmentDownloadUrl(id: number): string {
  return `/api/attachments/${id}/file?download=1`;
}

/* ---------------- calls ---------------- */

// A mount flattens to a different wire field name in three places — the query
// string, the multipart form and the reorder body. One map, so a fourth mount
// kind cannot be half-added.
const MOUNT_FIELD: Record<AttachmentMount['kind'], string> = {
  mother: 'mother_project_id',
  sub: 'sub_project_id',
  shot: 'storyboard_shot_id',
};

function mountParam(mount: AttachmentMount): string {
  return `${MOUNT_FIELD[mount.kind]}=${mount.id}`;
}

export function listAttachments(
  mount: AttachmentMount,
  deleted = false,
): Promise<AttachmentListResponse> {
  return apiGet<AttachmentListResponse>(
    `/api/attachments?${mountParam(mount)}${deleted ? '&deleted=1' : ''}`,
  );
}

export function uploadAttachment(
  mount: AttachmentMount,
  file: File,
  caption?: string,
): Promise<UploadedAttachment> {
  const form = new FormData();
  form.append('file', file);
  form.append(MOUNT_FIELD[mount.kind], String(mount.id));
  if (caption) form.append('caption', caption);
  return apiUpload<UploadedAttachment>('/api/attachments/upload', form);
}

export type MaterialKind = 'path_ref' | 'external_link' | 'text_note';

export function createMaterial(
  mount: MaterialMount,
  payload: {
    kind: MaterialKind;
    location?: string;
    text_content?: string;
    caption?: string;
  },
): Promise<Attachment> {
  return apiPost<Attachment>('/api/attachments', {
    ...payload,
    [MOUNT_FIELD[mount.kind]]: mount.id,
  });
}

// Image group ordering (PRD 7.3). expected_ordered_ids is the exact order the
// client rendered before the gesture; the server compares it transactionally
// before applying ordered_ids, so a same-set reorder on another device is 409.
export function reorderAttachments(
  mount: AttachmentMount,
  orderedIds: number[],
  expectedOrderedIds: number[],
): Promise<{ ok: boolean }> {
  return apiPost<{ ok: boolean }>('/api/attachments/reorder', {
    [MOUNT_FIELD[mount.kind]]: mount.id,
    ordered_ids: orderedIds,
    expected_ordered_ids: expectedOrderedIds,
  });
}

export function patchAttachment(
  id: number,
  payload: { revision: number; caption?: string; role?: string },
): Promise<Attachment> {
  return apiPatch<Attachment>(`/api/attachments/${id}`, payload);
}

export function deleteAttachment(id: number, revision: number): Promise<Attachment> {
  return apiPost<Attachment>(`/api/attachments/${id}/delete`, { revision });
}

export function restoreAttachment(id: number): Promise<Attachment> {
  return apiPost<Attachment>(`/api/attachments/${id}/restore`);
}
