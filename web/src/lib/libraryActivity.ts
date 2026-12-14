import { libraryRequest } from "./libraryTransport";

export type ActivityStatus = "info" | "success" | "running" | "error";

export type ActivityTraceSummary = {
  trace_id: string;
  name: string;
  root: string;
  status: ActivityStatus;
  started: number | null;
  duration_ms: number | null;
  span_count: number;
  error_code: string | null;
};

export type ActivitySpan = {
  span_id: string;
  trace_id: string;
  parent_id: string | null;
  name: string;
  status: ActivityStatus;
  started: number | null;
  ended: number | null;
  duration_ms: number | null;
  error_code: string | null;
  message: string | null;
  detail: Record<string, unknown> | null;
};

export type ActivityTreeSpan = ActivitySpan & { children: ActivityTreeSpan[] };

export type ActivityDiagnosis = {
  error_code: string;
  hint: string;
  span: string;
};

export type ActivityTraceDetail = {
  trace_id: string;
  spans: ActivitySpan[];
  tree: ActivityTreeSpan[];
  diagnosis: ActivityDiagnosis[];
};

export type ActivityErrorRow = {
  name: string;
  error_code: string;
  count: number;
  last_seen: number | null;
};

export function listActivityTraces(params: {
  limit?: number;
  status?: string;
  name?: string;
}): Promise<{ traces: ActivityTraceSummary[] }> {
  const q = new URLSearchParams();
  if (params.limit !== undefined) q.set("limit", String(params.limit));
  if (params.status) q.set("status", params.status);
  if (params.name) q.set("name", params.name);
  const suffix = q.toString() ? `?${q.toString()}` : "";
  return libraryRequest<{ traces: ActivityTraceSummary[] }>(`/activity${suffix}`);
}

export function listActivityErrors(hours = 24): Promise<{ errors: ActivityErrorRow[] }> {
  return libraryRequest<{ errors: ActivityErrorRow[] }>(`/activity/errors?hours=${hours}`);
}

export function getActivityTrace(traceId: string): Promise<ActivityTraceDetail> {
  return libraryRequest<ActivityTraceDetail>(`/activity/${encodeURIComponent(traceId)}`);
}

export function retryJob(jobId: string): Promise<unknown> {
  return libraryRequest(`/jobs/${encodeURIComponent(jobId)}/retry`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  });
}
