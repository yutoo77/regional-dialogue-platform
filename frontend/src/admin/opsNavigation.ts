import { navigateTo } from '../navigation';

const route = '/admin/diagnostics';
const panels = ['documents', 'jobs', 'history', 'usage'] as const;
export type OpsPanel = typeof panels[number];
export type OpsScope = { survey: string; hours: number; subject: string; status: 'all' | 'failed' | 'held';
  view: OpsPanel | ''; page: number; trace: string; incident: string };
const reference = /^[a-f0-9]{32}$/;
const codes = new Set(['budget_exhausted', 'approval_denied', 'ledger_unavailable', 'model_timeout', 'model_invalid_response',
  'model_unavailable', 'model_unknown', 'search_unavailable', 'processing_failed']);
const identifier = /^[a-zA-Z0-9_.-]{1,120}$/;
export const opsIdentifier = (value: string | null) => value && identifier.test(value) ? value : '';

export function readOpsScope(query: URLSearchParams): OpsScope {
  const view = query.get('view'), status = query.get('status'), hours = Number(query.get('hours')), page = Number(query.get('page'));
  const subject = query.get('subject') ?? '', trace = query.get('trace') ?? '', incident = query.get('incident') ?? '';
  return { view: panels.find(panel => panel === view) ?? '', survey: opsIdentifier(query.get('survey')),
    hours: [1, 24, 168].includes(hours) ? hours : 24,
    subject: reference.test(subject) ? subject : '', trace: view === 'history' && reference.test(trace) ? trace : '',
    status: status === 'failed' || status === 'held' ? status : 'all', incident: codes.has(incident) ? incident : '',
    page: Number.isSafeInteger(page) && page >= 1 && page <= 10000 ? page : 1 };
}

export function opsHref(scope: OpsScope) {
  const query = new URLSearchParams();
  if (scope.survey) query.set('survey', scope.survey);
  if (scope.hours !== 24) query.set('hours', String(scope.hours));
  if (scope.status !== 'all') query.set('status', scope.status);
  if (scope.subject) query.set('subject', scope.subject);
  if (scope.incident) query.set('incident', scope.incident);
  if (scope.view) query.set('view', scope.view);
  if (scope.page > 1) query.set('page', String(scope.page));
  if (scope.trace) query.set('trace', scope.trace);
  return query.size ? `${route}?${query}` : route;
}

export function opsReturnTo(value: string | null) {
  if (!value || value.length > 1024 || !/^\/admin\/diagnostics(?:\?|$)/.test(value)) return '';
  const url = new URL(value, 'https://rdp.invalid');
  if (url.pathname !== route || url.hash) return '';
  return opsHref(readOpsScope(url.searchParams));
}

export function openOps(scope: OpsScope, next: Partial<OpsScope>) {
  const nextUrl = new URL(opsHref({ ...scope, ...next }), window.location.href);
  const staffSurvey = opsIdentifier(new URLSearchParams(window.location.search).get('survey_id'));
  if (staffSurvey) nextUrl.searchParams.set('survey_id', staffSurvey);
  return navigateTo(nextUrl.href);
}
