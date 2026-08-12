// Typed wrappers over the inbox endpoints. See src/api.ts for the fetch
// + CSRF plumbing; here we just describe the shapes and call apiGet/apiPost.

import { apiGet, apiPost } from './api';

export type InboxStatus = 'pending' | 'discarded' | 'converted';

export interface InboxItem {
  id: number;
  title: string;
  source: string;
  first_reaction: string | null;
  links: string | null;
  status: InboxStatus;
  discarded_at: string | null;
  purge_after: string | null;
  created_at: string;
  updated_at: string;
}

export interface InboxCounts {
  pending: number;
  discarded: number;
}

export interface InboxListResponse {
  items: InboxItem[];
  counts: InboxCounts;
}

interface InboxItemResponse {
  item: InboxItem;
}

export function listInbox(status: 'pending' | 'discarded'): Promise<InboxListResponse> {
  return apiGet<InboxListResponse>(`/api/inbox?status=${status}`);
}

export function createInbox(payload: {
  title: string;
  first_reaction?: string;
  links?: string;
}): Promise<InboxItem> {
  return apiPost<InboxItemResponse>('/api/inbox', payload).then((r) => r.item);
}

export function discardInbox(id: number): Promise<InboxItem> {
  return apiPost<InboxItemResponse>(`/api/inbox/${id}/discard`).then((r) => r.item);
}

export function restoreInbox(id: number): Promise<InboxItem> {
  return apiPost<InboxItemResponse>(`/api/inbox/${id}/restore`).then((r) => r.item);
}
