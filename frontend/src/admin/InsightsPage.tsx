import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { ArrowDownToLine, ArrowLeft, ArrowRight, Check, ChevronRight, Columns2, Filter, FileText, ListChecks, LoaderCircle, PencilLine, Plus, Rows2, X } from "lucide-react";
import { api, type Survey } from "../api";
import { navigateTo, useUnsavedChanges } from "../navigation";
import { Empty } from "../ui";
import { issueStatusLabel, type ImprovementIssue, type InsightCandidate, type InsightFilters, type InsightGroup, type Insights } from "./insightsTypes";
import TrendSavedSummary from "./TrendSavedSummary";
import AnalysisFilters from "./AnalysisFilters";
import TrendOverview, { evaluationLabels, TrendDetails } from "./TrendOverview";
import IssueHistory from "./IssueHistory";
import "./insights.css";
import "./staff-workflow.css";
import { canUseForIssue } from "./insightsTypes";
import { useStaffAccess } from "./StaffAccess";
import StaffAssignee from "./StaffAssignee";
import { StaffToolButton, StaffToolLink } from "./StaffToolButton";

type AnalysisTab = "overview" | "groups" | "issues" | "opinions";
const initialTab = (): AnalysisTab => {
  const value = new URLSearchParams(window.location.search).get("tab");
  return value === "groups" || value === "issues" || value === "opinions" ? value : "overview";
};
const issueFilterFrom = (query: URLSearchParams) => {
  const status = query.get("issue_status") || "";
  return Object.hasOwn(issueStatusLabel, status) ? status : "";
};
function caseReturnFrom(query: URLSearchParams, surveyId: string) {
  const issueId = query.get("issue_id");
  const target = query.get("return_to");
  if (query.get("tab") !== "issues" || !issueId || !target || !surveyId) return null;
  try {
    const url = new URL(target, window.location.origin);
    const ids = url.searchParams.getAll("survey_id");
    if (url.origin !== window.location.origin || url.pathname !== "/admin/results" || ids.length !== 1 || ids[0] !== surveyId) return null;
    return { issueId, surveyId, url: url.pathname + url.search + url.hash };
  } catch {
    return null;
  }
}
const blankFilters = (): InsightFilters => {
  const q = new URLSearchParams(window.location.search);
  return { date_from: q.get("date_from") ?? "", date_to: q.get("date_to") ?? "", category: q.get("category") ?? "", location: q.get("location") ?? "", sentiment: q.get("sentiment") ?? "", status: q.get("status") || "eligible", schema_id: q.get("schema_id") ?? "", granularity: q.get("granularity") === "week" ? "week" : "day", repeated: q.get("repeated") === "1" ? "1" : "" };
};
function queryFor(surveyId: string, filters: InsightFilters) {
  const q = new URLSearchParams(); if (surveyId) q.set("survey_id", surveyId);
  Object.entries(filters).forEach(([key, value]) => { if (key !== "repeated" && value) q.set(key, value); }); return q;
}
const truncate = (text: string, size = 140) => text.length > size ? text.slice(0, size) + "…" : text;
const caseQuoteDate = new Intl.DateTimeFormat("ja-JP", { year: "numeric", month: "2-digit", day: "2-digit", timeZone: "Asia/Tokyo" });
const insightDate = (value: string) => { const date = new Date(value); return Number.isFinite(date.getTime()) ? date.toLocaleString("ja-JP", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Tokyo" }) : "日時不明"; };

function sameTitleContexts(issues: ImprovementIssue[]) {
  const titles = new Map<string, ImprovementIssue[]>();
  for (const issue of issues) {
    const group = titles.get(issue.title);
    if (group) group.push(issue);
    else titles.set(issue.title, [issue]);
  }
  const contexts = new Map<string, string>();
  for (const group of titles.values()) {
    if (group.length < 2) continue;
    const differentPlaces = new Set(group.map(issue => issue.group_key?.location)).size > 1;
    const labels = new Map<string, ImprovementIssue[]>();
    for (const issue of group) {
      const place = differentPlaces ? issue.group_key?.location : null;
      const label = "登録 " + insightDate(issue.created_at) + (place ? " · " + place : "");
      const matches = labels.get(label);
      if (matches) matches.push(issue);
      else labels.set(label, [issue]);
    }
    for (const [label, matches] of labels) {
      matches.sort((a, b) => a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id));
      matches.forEach((issue, index) => contexts.set(issue.id, matches.length > 1 ? label + " · 同名 " + (index + 1) : label));
    }
  }
  return contexts;
}

export default function InsightsPage({ surveyId, surveys }: { surveyId: string; surveys: Survey[] }) {
  const { canEdit, canManage } = useStaffAccess();
  const [draft, setDraft] = useState<InsightFilters>(blankFilters), [applied, setApplied] = useState<InsightFilters>(blankFilters);
  const [data, setData] = useState<Insights | null>(null), [loading, setLoading] = useState(true), [error, setError] = useState("");
  const [issueList, setIssueList] = useState<ImprovementIssue[]>([]), [listLoading, setListLoading] = useState(true), [listError, setListError] = useState("");
  const [notice, setNotice] = useState(""), [tab, setTab] = useState<AnalysisTab>(initialTab);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const filterButton = useRef<HTMLButtonElement>(null);
  const closeFilters = () => {
    setFiltersOpen(false);
    filterButton.current?.focus({ preventScroll: true });
  };
  const [selectedGroupId, setSelectedGroupId] = useState(new URLSearchParams(window.location.search).get("group_id") || "");
  const [focusIds, setFocusIds] = useState<string[]>([]), [sourceSelection, setSourceSelection] = useState<string[]>([]);
  const [issue, setIssue] = useState<ImprovementIssue | null>(null), [createOpen, setCreateOpen] = useState(false);
  const [caseSourceDetails, setCaseSourceDetails] = useState<string | null>(null);
  const [requestedIssue, setRequestedIssue] = useState(() => initialTab() === "issues" ? new URLSearchParams(window.location.search).get("issue_id") || "" : "");
  const [caseReturn, setCaseReturn] = useState(() => caseReturnFrom(new URLSearchParams(window.location.search), surveyId));
  const [issueTitle, setIssueTitle] = useState(""), [issueNote, setIssueNote] = useState(""), [issueStatus, setIssueStatus] = useState("needs_review");
  const [assigneeId, setAssigneeId] = useState("");
  const [editingIssue, setEditingIssue] = useState(false);
  const [issueBusy, setIssueBusy] = useState(false), [issueFilter, setIssueFilter] = useState(() => issueFilterFrom(new URLSearchParams(window.location.search))), [issueError, setIssueError] = useState("");
  const [showIssueFilter, setShowIssueFilter] = useState(false);
  const [failedIssueId, setFailedIssueId] = useState("");
  const [comparing, setComparing] = useState(false);
  const previousSurvey = useRef(surveyId), currentSurvey = useRef(surveyId), issueRequest = useRef(0), mounted = useRef(true);
  currentSurvey.current = surveyId;
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const groupDetailRef = useRef<HTMLElement>(null), issueDetailRef = useRef<HTMLElement>(null);
  const issueDetailHeading = useRef<HTMLHeadingElement>(null);
  const issueOpener = useRef<HTMLButtonElement | null>(null), editIssueButton = useRef<HTMLButtonElement | null>(null), issueStatusInput = useRef<HTMLSelectElement | null>(null);
  const issueListHeading = useRef<HTMLHeadingElement>(null);
  const query = useMemo(() => queryFor(surveyId, applied), [surveyId, applied]), queryText = query.toString();
  const currentQuery = useRef(queryText); currentQuery.current = queryText;
  const fullSummaryScope = !!surveyId && !applied.date_from && !applied.date_to && !applied.category
    && !applied.location && !applied.sentiment && applied.status === "eligible";
  const showingAnalysis = tab !== "issues";
  const selectedIssueId = issue?.id || requestedIssue;
  const caseTopicUrl = tab === "issues" && caseReturn?.surveyId === surveyId && caseReturn.issueId === selectedIssueId ? caseReturn.url : "";
  const caseReturnLabel = caseTopicUrl && new URL(caseTopicUrl, window.location.origin).searchParams.has("voice") ? "意見" : "話題";
  const selectedGroup = data?.groups.find(group => group.id === selectedGroupId);
  const filtersDirty = JSON.stringify(draft) !== JSON.stringify(applied);
  const issueDirty = !!issue && (issueTitle !== issue.title || issueStatus !== issue.status || issueNote !== issue.note || assigneeId !== (issue.assignee_id || ""));
  const newIssueDefaultTitle = selectedGroup ? `${selectedGroup.location ? selectedGroup.location + "の" : ""}${selectedGroup.category}を確認` : "";
  const createDirty = !!selectedGroup && (!!sourceSelection.length || (createOpen && (issueTitle !== newIssueDefaultTitle || issueStatus !== "needs_review" || !!issueNote.trim() || !!assigneeId)));
  const confirmEditing = useUnsavedChanges(issueDirty || createDirty || issueBusy, issueBusy ? "保存処理中です。移動すると結果をこの画面で確認できません。移動しますか？" : "未保存の変更があります。入力を破棄して移動しますか？");
  useUnsavedChanges(filtersDirty, "分析条件の入力が未適用です。入力を破棄して移動しますか？");
  const resetEditing = () => {
    issueRequest.current += 1;
    setIssueBusy(false);
    setRequestedIssue("");
    setAssigneeId(issue?.assignee_id || "");
    if (issue) { setIssueTitle(issue.title); setIssueStatus(issue.status); setIssueNote(issue.note); }
    setEditingIssue(false); setCreateOpen(false); setSourceSelection([]); setIssueError(""); setFailedIssueId("");
  };
  const allowTransition = () => { if (!confirmEditing()) return false; resetEditing(); return true; };
  useEffect(() => {
    const restoreRoute = () => {
      if (window.location.pathname !== "/admin/insights") return;
      const parameters = new URLSearchParams(window.location.search);
      if ((parameters.get("survey_id") || "") !== surveyId) return;
      const nextTab = initialTab();
      const filters = blankFilters();
      issueRequest.current += 1;
      setDraft(filters); setApplied(filters); setTab(nextTab);
      setIssue(null); setIssueBusy(false); setIssueError(""); setFailedIssueId(""); setNotice("");
      setRequestedIssue(nextTab === "issues" ? parameters.get("issue_id") || "" : "");
      setCaseReturn(caseReturnFrom(parameters, surveyId));
      setIssueFilter(nextTab === "issues" ? issueFilterFrom(parameters) : "");
      setSelectedGroupId(nextTab === "groups" ? parameters.get("group_id") || "" : "");
      setFocusIds([]); setSourceSelection([]); setCreateOpen(false); setComparing(false);
    };
    window.addEventListener("rdp:navigate", restoreRoute);
    window.addEventListener("popstate", restoreRoute);
    return () => {
      window.removeEventListener("rdp:navigate", restoreRoute);
      window.removeEventListener("popstate", restoreRoute);
    };
  }, [surveyId]);
  const load = useCallback(async () => {
    const next = await api<Insights>("/insights?" + queryText); if (currentQuery.current === queryText) setData(next); return next;
  }, [queryText]);
  const reloadIssues = useCallback(async (canApply: () => boolean = () => true) => {
    const q = surveyId ? `?survey_id=${encodeURIComponent(surveyId)}` : "";
    const next = await api<ImprovementIssue[]>("/improvement-issues" + q);
    if (mounted.current && currentSurvey.current === surveyId && canApply()) setIssueList(next);
    return next;
  }, [surveyId]);
  useEffect(() => {
    if (previousSurvey.current !== surveyId) {
      previousSurvey.current = surveyId;
      setDraft(f => ({ ...f, category: "", schema_id: "" })); setApplied(f => ({ ...f, category: "", schema_id: "" }));
      setSelectedGroupId(""); setIssue(null); setEditingIssue(false); setRequestedIssue(""); setFailedIssueId(""); setFocusIds([]); setCreateOpen(false); setSourceSelection([]);
    }
  }, [surveyId]);
  useEffect(() => {
    if (!showingAnalysis) return;
    let current = true; setLoading(true); setData(null); setError("");
    void api<Insights>("/insights?" + queryText).then(next => { if (current) setData(next); }).catch(e => { if (current) setError(e.message); }).finally(() => current && setLoading(false));
    return () => { current = false; };
  }, [queryText, showingAnalysis]);
  useEffect(() => {
    let current = true; setListLoading(true); setIssueList([]); setListError(""); setIssue(null); setIssueBusy(false); issueRequest.current += 1;
    const q = surveyId ? `?survey_id=${encodeURIComponent(surveyId)}` : "";
    void api<ImprovementIssue[]>("/improvement-issues" + q).then(items => { if (current) setIssueList(items); }).catch(e => current && setListError(e.message)).finally(() => current && setListLoading(false));
    return () => { current = false; };
  }, [surveyId]);
  useEffect(() => {
    const u = new URL(window.location.href); u.search = queryText; u.searchParams.set("tab", tab);
    if ((tab !== "overview" || !fullSummaryScope) && u.hash.startsWith("#saved-summary")) u.hash = "";
    if (tab === "groups" && selectedGroupId) u.searchParams.set("group_id", selectedGroupId);
    if (tab === "groups" && applied.repeated) u.searchParams.set("repeated", applied.repeated);
    if (tab === "issues" && selectedIssueId) u.searchParams.set("issue_id", selectedIssueId);
    if (tab === "issues" && issueFilter) u.searchParams.set("issue_status", issueFilter);
    if (caseTopicUrl) u.searchParams.set("return_to", caseTopicUrl);
    window.history.replaceState(null, "", u);
    window.dispatchEvent(new Event("rdp:insights-tab"));
  }, [queryText, tab, selectedGroupId, selectedIssueId, issueFilter, caseTopicUrl, applied.repeated, fullSummaryScope]);
  useEffect(() => {
    const region = groupDetailRef.current;
    if (!selectedGroup || !region) return;
    region.focus({ preventScroll: true });
    const top = region.getBoundingClientRect().top;
    if (top < 0 || top > window.innerHeight / 2) region.scrollIntoView({ block: "start" });
  }, [selectedGroupId, !!selectedGroup]);
  useEffect(() => {
    if (!issue?.id) return;
    issueDetailHeading.current?.focus({ preventScroll: true });
    if (window.matchMedia("(max-width: 920px)").matches) issueDetailRef.current?.scrollIntoView({ behavior: "instant", block: "start" });
  }, [issue?.id]);
  useEffect(() => { if (editingIssue) issueStatusInput.current?.focus({ preventScroll: true }); }, [editingIssue]);
  const schemas = surveys.filter(s => !surveyId || s.id === surveyId).flatMap(s => s.schemas.map(schema => ({ ...schema, survey_title: s.title })));
  const categories = [...new Set(schemas.flatMap(s => s.categories))].sort();
  const groupCandidates = data?.candidates.filter(candidate => selectedGroup?.candidate_ids.includes(candidate.id)) ?? [];
  const displayedCandidates = data?.candidates.filter(candidate => !focusIds.length || focusIds.includes(candidate.id)) ?? [];
  const groups = applied.repeated ? data?.repeated_groups ?? [] : data?.groups ?? [];
  const visibleIssues = issueList.filter(item => !issueFilter || item.status === issueFilter);
  const issueContexts = useMemo(() => sameTitleContexts(issueList), [issueList]);
  const missingLocationMerge = !!selectedGroup && !selectedGroup.location && sourceSelection.length > 1;
  const summaryOrigins = [...new Set(data?.candidates.map(candidate => candidate.origin))].sort();
  const linkToCandidate = (candidateId: string, candidateSurveyId = surveyId, hash = "") => {
    const back = new URLSearchParams(queryText); back.set("tab", tab);
    if (selectedGroupId) back.set("group_id", selectedGroupId);
    if (tab === "groups" && applied.repeated) back.set("repeated", applied.repeated);
    if (tab === "issues" && issue) back.set("issue_id", issue.id);
    if (tab === "issues" && issueFilter) back.set("issue_status", issueFilter);
    if (caseTopicUrl) back.set("return_to", caseTopicUrl);
    const q = new URLSearchParams({ candidate_id: candidateId, source: "1", return_to: "/admin/insights?" + back + hash }); if (candidateSurveyId) q.set("survey_id", candidateSurveyId);
    return "/admin/review?" + q;
  };
  const applyChange = (change: Partial<InsightFilters>) => {
    if (!allowTransition()) return false;
    const next = { ...applied, ...change }; setDraft({ ...draft, ...change }); setApplied(next); setFocusIds([]); setSelectedGroupId(""); setIssue(null); setNotice("");
    return true;
  };
  const apply = (event: FormEvent) => { event.preventDefault(); if (applyChange({ ...draft })) closeFilters(); };
  const changeTab = (next: AnalysisTab) => {
    if (next === tab) return true;
    if (!allowTransition()) return false;
    setTab(next); setSelectedGroupId(""); if (next !== "issues") setIssue(null); return true;
  };
  const openGroup = (group: InsightGroup) => {
    if (!allowTransition()) return;
    const url = new URL(window.location.href);
    url.searchParams.set("tab", "groups"); url.searchParams.set("group_id", group.id);
    window.history.pushState(null, "", url);
    setSelectedGroupId(group.id); setTab("groups"); setIssue(null); setComparing(false);
    setSourceSelection([]);
    setIssueTitle(`${group.location ? group.location + "の" : ""}${group.category}を確認`); setIssueNote(""); setIssueStatus("needs_review"); setAssigneeId(""); setNotice(""); setCreateOpen(false);
  };
  const closeGroup = () => {
    if (!allowTransition()) return;
    const previousId = selectedGroupId;
    setSelectedGroupId("");
    requestAnimationFrame(() => document.getElementById("trend-group-" + previousId)?.focus());
  };
  const startGroupIssue = () => {
    const eligible = groupCandidates.filter(canUseForIssue);
    setSourceSelection(eligible.length === 1 ? [eligible[0].id] : []);
    setIssueTitle(newIssueDefaultTitle); setIssueNote(""); setIssueStatus("needs_review"); setAssigneeId("");
    setIssueError(""); setCreateOpen(true);
  };
  const activateIssue = (detail: ImprovementIssue) => {
    setCaseSourceDetails(null);
    setEditingIssue(false);
    setIssue(detail); setIssueTitle(detail.title); setIssueStatus(detail.status); setIssueNote(detail.note); setAssigneeId(detail.assignee_id || "");
    setTab("issues"); setRequestedIssue(""); setSelectedGroupId(""); setSourceSelection([]); setCreateOpen(false); setIssueError("");
  };
  const openIssue = async (id: string, opener?: HTMLButtonElement) => {
    if (issue?.id === id && !issueError) return;
    if (!allowTransition()) return;
    issueOpener.current = opener ?? null;
    const request = ++issueRequest.current; setIssueBusy(true); setIssueError(""); setNotice(""); setTab("issues"); setSelectedGroupId("");
    try { const detail = await api<ImprovementIssue>(`/improvement-issues/${encodeURIComponent(id)}`); if (mounted.current && request === issueRequest.current) activateIssue(detail); }
    catch (error) {
      if (mounted.current && request === issueRequest.current) {
        setRequestedIssue("");
        setFailedIssueId(id);
        setIssueError(error instanceof Error ? error.message : "対応を読み込めませんでした。");
      }
    }
    finally { if (mounted.current && request === issueRequest.current) setIssueBusy(false); }
  };
  useEffect(() => {
    if (tab !== "issues" || !requestedIssue || listLoading || listError) return;
    if (issueList.some(item => item.id === requestedIssue)) void openIssue(requestedIssue);
    else { setRequestedIssue(""); setIssueError("この調査では対応が見つかりません。"); }
  }, [tab, requestedIssue, listLoading, listError, issueList]);
  const closeIssue = () => {
    if (!allowTransition()) return;
    const fallback = issue?.id;
    setIssue(null);
    requestAnimationFrame(() => {
      const row = issueOpener.current?.isConnected ? issueOpener.current : document.getElementById("issue-row-" + fallback);
      (row ?? issueListHeading.current)?.focus();
    });
  };
  const cancelIssueEdit = () => {
    if (allowTransition()) requestAnimationFrame(() => editIssueButton.current?.focus({ preventScroll: true }));
  };
  const refreshSavedIssue = async (request: number) => {
    const current = () => mounted.current && currentSurvey.current === surveyId && request === issueRequest.current;
    try {
      await reloadIssues(current);
      if (current()) setListError("");
    } catch {
      if (current()) setListError("保存は完了しましたが、一覧の再取得に失敗しました。");
    }
  };
  const createIssue = async (event: FormEvent) => {
    event.preventDefault(); if (!canEdit || !selectedGroup || !sourceSelection.length || missingLocationMerge || issueBusy) return;
    const request = ++issueRequest.current;
    setIssueBusy(true); setIssueError("");
    try {
      const created = await api<ImprovementIssue>("/improvement-issues", "POST", { title: issueTitle, candidate_ids: sourceSelection, note: issueNote, status: issueStatus, ...(assigneeId ? { assignee_id: assigneeId } : {}) });
      if (!mounted.current || request !== issueRequest.current) return;
      activateIssue(created);
      setIssueList(items => [created, ...items.filter(item => item.id !== created.id)]);
      setNotice("対応を登録しました。");
      void refreshSavedIssue(request);
    } catch (error) { if (mounted.current && request === issueRequest.current) setIssueError(error instanceof Error ? error.message : "改善検討を保存できませんでした。入力を保持しています。"); }
    finally { if (mounted.current && request === issueRequest.current) setIssueBusy(false); }
  };
  const saveIssue = async (event: FormEvent) => {
    event.preventDefault(); if (!canEdit || !issue || issueBusy) return;
    const request = ++issueRequest.current;
    setIssueBusy(true); setIssueError("");
    try {
      const updated = await api<ImprovementIssue>(`/improvement-issues/${issue.id}`, "PATCH", { title: issueTitle, status: issueStatus, note: issueNote, expected_revision: issue.revision, ...(assigneeId !== (issue.assignee_id || "") ? { assignee_id: assigneeId || null } : {}) });
      if (!mounted.current || request !== issueRequest.current) return;
      activateIssue(updated);
      setIssueList(items => [updated, ...items.filter(item => item.id !== updated.id)]);
      requestAnimationFrame(() => editIssueButton.current?.focus({ preventScroll: true }));
      setNotice("対応を保存しました。");
      void refreshSavedIssue(request);
    } catch (error) { if (mounted.current && request === issueRequest.current) setIssueError(`${error instanceof Error ? error.message : "更新できませんでした。"} 入力を保持しています。`); }
    finally { if (mounted.current && request === issueRequest.current) setIssueBusy(false); }
  };
  const renderQuotes = (candidate: InsightCandidate) => (issue ? candidate.evidence : candidate.evidence.slice(0, 2)).map((evidence, i) => {
    const source = candidate.source_evidence?.find(item => item.message_id === evidence.message_id && item.quote === evidence.quote) || issue?.source_evidence?.find(item => item.candidate_id === candidate.id && item.message_id === evidence.message_id && item.quote === evidence.quote);
    const date = source?.created_at ? new Date(source.created_at) : null;
    return <blockquote key={i}>{evidence.quote}{date && Number.isFinite(date.getTime()) &&
      <footer><time dateTime={date.toISOString()}>{issue ? caseQuoteDate.format(date) : insightDate(date.toISOString())}</time></footer>}</blockquote>;
  });
  const renderSourceLink = (candidate: InsightCandidate) => {
    const url = linkToCandidate(candidate.id, candidate.survey_id);
    return <StaffToolLink label="来訪者の発言" icon={FileText} tooltipSide="right" href={url} onClick={event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      navigateTo(url);
    }} />;
  };
  const renderCandidate = (candidate: InsightCandidate, inGroup = false) => {
    const href = linkToCandidate(candidate.id, candidate.survey_id);
    const selecting = inGroup && createOpen && canEdit;
    const compare = inGroup && comparing;
    const usable = canUseForIssue(candidate);
    return <article key={candidate.id} className="insight-opinion trend-reading-row">
      <div className="trend-reading-line">
        {selecting && <input type="checkbox" aria-label={candidate.summary + "を選択"} disabled={!usable || issueBusy}
          checked={sourceSelection.includes(candidate.id)} onChange={event =>
            setSourceSelection(ids => event.target.checked ? [...ids, candidate.id] : ids.filter(id => id !== candidate.id))} />}
        <a href={href} className="trend-reading-link" onClick={event => {
          if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          navigateTo(href);
        }}><span>{candidate.summary || candidate.evidence[0]?.quote || candidate.category}</span><ChevronRight size={17} aria-hidden="true"/></a>
      </div>
      {selecting && !usable && <small>保留・除外中</small>}
      {compare && <div className="trend-compare-source">
        {renderQuotes(candidate)}
        {candidate.location_label && candidate.location && <p>元の表記：{candidate.location}</p>}
      </div>}
    </article>;
  };
  const renderCaseSource = (candidate: InsightCandidate) => {
    const expanded = caseSourceDetails === candidate.id;
    const triggerId = "case-source-toggle-" + candidate.id;
    const panelId = "case-source-" + candidate.id;
    const place = candidate.location_label || candidate.location;
    const sourceChanged = issue?.source_changes?.some(change => change.candidate_id === candidate.id);
    return <article className="insight-opinion case-source" key={candidate.id} onKeyDown={event => {
      if (event.key === "Escape" && expanded) {
        event.preventDefault();
        setCaseSourceDetails(null);
        document.getElementById(triggerId)?.focus();
      }
    }}>
      <h4><button type="button" id={triggerId} className="case-source-toggle" aria-expanded={expanded} aria-controls={panelId}
        onClick={() => setCaseSourceDetails(expanded ? null : candidate.id)}>
        <span>{candidate.summary || candidate.category}</span><ChevronRight size={17} aria-hidden="true" />
      </button></h4>
      <div id={panelId} className="case-source-quotes" hidden={!expanded}>
        {place && <p className="insight-opinion-info">場所：{place}</p>}
        {sourceChanged && <p className="insight-source-change">元の意見は対応の登録後に更新されています。</p>}
        <div className="case-quote-heading"><h5>来訪者の言葉</h5>{renderSourceLink(candidate)}</div>
        {candidate.evidence.length ? renderQuotes(candidate) : <p>引用はありません。</p>}
      </div>
    </article>;
  };
  const caseFilterButton = <StaffToolButton icon={Filter} label="状況で絞り込み" aria-expanded={showIssueFilter}
    data-active={!!issueFilter} tooltipSide="left" aria-controls="case-status-filter" onClick={() => setShowIssueFilter(open => !open)} />;
  const renderGroup = (group: InsightGroup) => <button type="button" id={"trend-group-" + group.id}
    className="insight-group-card" key={group.id} onClick={() => openGroup(group)}>
    <span className="trend-group-content"><strong>{group.category}</strong>{group.location && <small>{group.location}</small>}</span>
    <span className="trend-count">{group.opinion_count}件<ChevronRight size={16} aria-hidden="true" /></span>
  </button>;

  return <div className={`insights-page ${tab === "issues" ? "case-studio staff-workflow" : "trend-studio"}${tab === "issues" && issue ? " reading-case" : ""}`}>
    <header className="page-heading insight-page-heading">
      <h1 ref={issueListHeading} tabIndex={-1}>{tab === "issues" ? "対応" : "傾向"}</h1>
      {tab === "issues" && !issue && caseFilterButton}
      {tab !== "issues" && <div className="trend-tools">
        <StaffToolButton ref={filterButton} icon={Filter} label="絞り込み" tooltipSide="left" aria-controls="trend-filters" aria-expanded={filtersOpen} onClick={() => setFiltersOpen(open => !open)} />
        <StaffToolLink icon={ArrowDownToLine} label="CSVをダウンロード" tooltipSide="left" href={"/api/export.csv?" + queryText} aria-disabled={loading || !data} onClick={event => { if (loading || !data) event.preventDefault(); }} download />
      </div>}
    </header>
    {tab !== "issues" && <nav className="insight-tabs trend-tabs" aria-label="傾向の表示">
      <button type="button" aria-pressed={tab === "overview"} onClick={() => changeTab("overview")}>主な声</button>
      <button type="button" aria-pressed={tab === "groups"} onClick={() => { if (selectedGroup && tab === "groups") closeGroup(); else changeTab("groups"); }}>場所・分類</button>
      <button type="button" aria-pressed={tab === "opinions"} onClick={() => changeTab("opinions")}>すべての意見</button>
    </nav>}
    {notice && <div className={tab === "issues" ? "insight-case-notice" : "alert info"} role="status">{notice}</div>}
    {issueError && !editingIssue && <div className="alert error" role="alert">
      <span>{issueError}</span>
      {failedIssueId && <button type="button" className="text-button" disabled={issueBusy} onClick={() => void openIssue(failedIssueId, issueOpener.current ?? undefined)}>再読み込み</button>}
    </div>}
    {tab !== "issues" && <>
      <AnalysisFilters groupView={tab === "groups"} expanded={filtersOpen} onClose={closeFilters} draft={draft} applied={applied} categories={categories} schemas={schemas} locations={data?.by_location.map(row => row.label) ?? []} loading={loading} onDraft={setDraft} onApply={apply} onChange={applyChange} />
      {error && <div className="alert error" role="alert">{error}<button className="text-button" onClick={() => { setLoading(true); setError(""); void load().catch(error => setError(error.message)).finally(() => setLoading(false)); }}>集計を再試行</button></div>}
      {loading && <p className="insight-loading" role="status"><LoaderCircle size={18} className="spin" />集計を更新しています…</p>}
    </>}
    {tab !== "issues" && data && <>
      {!data.summary.opinions && <Empty title="条件に合う意見がありません">期間や絞り込みを変えて確認してください。</Empty>}
      {tab === "overview" && data.summary.opinions > 0 && <TrendOverview data={data} sourceUrl={linkToCandidate} showOpinions={ids => {
        if (changeTab("opinions")) setFocusIds(ids);
      }} />}
      {tab === "overview" && fullSummaryScope && summaryOrigins.length > 0 && <TrendSavedSummary key={queryText + ":" + summaryOrigins.join(",")}
        surveyId={surveyId} schemaId={applied.schema_id} origins={summaryOrigins}
        sourceUrl={(id, hash) => linkToCandidate(id, surveyId, hash)} />}
      {tab === "groups" && data.summary.opinions > 0 && <>
        {!selectedGroup && <>
          <div className="insight-group-grid">{groups.map(renderGroup)}</div>
          {!groups.length && <Empty title="条件に合う意見がありません" />}
        </>}
        {selectedGroup && <section ref={groupDetailRef} tabIndex={-1} className="insight-group-detail trend-group-reading" aria-label="関連する声の詳細">
          <button type="button" className="text-button trend-group-back" disabled={issueBusy} onClick={closeGroup}><ArrowLeft size={16} aria-hidden="true" />場所・分類</button>
          <div className="trend-reading-heading">
            <div><h2>{selectedGroup.category}</h2>{selectedGroup.location && <p>{selectedGroup.location}</p>}</div>
            <div className="trend-tools">
              {(groupCandidates.length > 1 || groupCandidates.some(candidate => candidate.evidence.length)) &&
                <StaffToolButton icon={groupCandidates.length === 1 ? FileText : comparing ? Rows2 : Columns2}
                  label={groupCandidates.length === 1 ? (comparing ? "発言を閉じる" : "発言を見る") : (comparing ? "比較を閉じる" : "発言を比較")}
                  aria-pressed={comparing} onClick={() => setComparing(value => !value)} />}
              {canEdit && groupCandidates.some(canUseForIssue) && !createOpen &&
                <StaffToolButton icon={Plus} label="対応に登録" tooltipSide="left" onClick={startGroupIssue}/>}
            </div>
          </div>
          {createOpen && <div className="trend-selection-heading">
            <h3>対応に含める意見</h3>
            <StaffToolButton label="すべて選択" icon={ListChecks} disabled={issueBusy}
              onClick={() => setSourceSelection(groupCandidates.filter(canUseForIssue).map(candidate => candidate.id))} />
            <StaffToolButton label="登録をやめる" icon={X} disabled={issueBusy} tooltipSide="left" onClick={() => { if (allowTransition()) setCreateOpen(false); }}/>
          </div>}
          <div className={comparing ? "trend-reading-list is-comparing" : "trend-reading-list"}>
            {groupCandidates.map(candidate => renderCandidate(candidate, true))}
          </div>
          {createOpen && !selectedGroup.location && groupCandidates.length > 1 && <p className="trend-selection-note">場所が分からないため、対応には意見を1件ずつ登録してください。</p>}
          {createOpen && <form className="insight-issue-form insight-create-form" onSubmit={createIssue} aria-label="新しい改善検討">
            <label>件名<input aria-label="新しい改善検討の名前" required maxLength={160} value={issueTitle} onChange={e => setIssueTitle(e.target.value)} disabled={issueBusy} /></label>
            <details className="insight-create-details"><summary>担当・状況・メモ</summary><StaffAssignee value={assigneeId} onChange={setAssigneeId}/><label>状況<select aria-label="新しい改善検討の状況" value={issueStatus} onChange={e => setIssueStatus(e.target.value)} disabled={issueBusy}>{Object.entries(issueStatusLabel).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label><label>メモ<textarea aria-label="新しい改善検討のメモ" rows={3} value={issueNote} onChange={e => setIssueNote(e.target.value)} disabled={issueBusy} maxLength={4000} /></label></details>
            <button className="button" disabled={issueBusy || !sourceSelection.length || missingLocationMerge}>{issueBusy ? <LoaderCircle size={17} className="spin" /> : <Plus size={17} />}登録{sourceSelection.length > 0 ? "（" + sourceSelection.length + "件）" : ""}</button>
          </form>}
          {!!selectedGroup.improvement_issue_ids.length && <details className="trend-related-cases"><summary>登録済みの対応</summary>{selectedGroup.improvement_issue_ids.map(id => <button type="button" className="text-button" key={id} onClick={() => void openIssue(id)}>{issueList.find(item => item.id === id)?.title || "対応を開く"}<ChevronRight size={16} /></button>)}</details>}
          <details className="insight-group-definition"><summary>集計の範囲</summary>
            <p>{selectedGroup.opinion_count}件の意見・{selectedGroup.conversation_count}件の会話</p>
            <p>{selectedGroup.grouping_note}</p>
            {!!selectedGroup.reviewed_location_labels?.length && <p>元の場所表現：{selectedGroup.original_locations.join(" ／ ")}</p>}
            <p>{selectedGroup.item_label} · 調査設定 第{selectedGroup.schema_version}版</p>
          </details>
        </section>}
      </>}
      {tab === "opinions" && data.summary.opinions > 0 && <>{!!focusIds.length && <div className="insight-section-heading"><h2>選択した意見</h2><button className="text-button" onClick={() => setFocusIds([])}>絞り込みを解除</button></div>}<div className="insight-opinion-grid">{displayedCandidates.map(candidate => renderCandidate(candidate))}</div></>}
      {tab === "overview" && data.summary.opinions > 0 && <details className="trend-details">
        <summary>詳細な集計</summary>
        <TrendDetails
          data={data} granularity={applied.granularity} apply={applyChange}
          openGroup={group => openGroup(group)}
          openRepeated={() => { if (changeTab("groups")) { setDraft(f => ({ ...f, repeated: "1" })); setApplied(f => ({ ...f, repeated: "1" })); } }}
          openProposals={ids => { if (changeTab("opinions")) setFocusIds(ids); }}
          canManage={canManage}
          onSurveySettings={id => `/admin/surveys?survey_id=${encodeURIComponent(id)}`}
        />
      </details>}
    </>}
    {tab === "issues" && <>
      {listError && <p className="alert error" role="alert">{listError}<button className="text-button" onClick={() => { setListLoading(true); void reloadIssues().then(() => setListError("")).catch(e => setListError(e.message)).finally(() => setListLoading(false)); }}>一覧を再取得</button></p>}
      {(listLoading || issueBusy) && <p className="insight-loading" role="status"><LoaderCircle className="spin" size={18} />{issueBusy ? "対応を処理しています…" : "対応を読み込んでいます…"}</p>}
      <div className={`insight-case-workspace ${issue ? "has-case" : ""}`}>
        <section className="insight-case-list" aria-label="対応一覧">
          <header className="insight-issues-scope" hidden={!issue && !showIssueFilter}>
            {issue && <><h2>対応一覧</h2>{caseFilterButton}</>}
            <select hidden={!showIssueFilter} id="case-status-filter" aria-label="対応状況で絞り込み" value={issueFilter} onChange={e => { if (allowTransition()) { setIssueFilter(e.target.value); setIssue(null); } }}>
              <option value="">すべての状況</option>
              {Object.entries(issueStatusLabel).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </header>
          <div className="insight-issue-list">{visibleIssues.map(item => <button
            type="button" key={item.id} id={"issue-row-" + item.id}
            className="insight-issue-row" aria-current={issue?.id === item.id ? "true" : undefined}
            disabled={issueBusy} onClick={event => void openIssue(item.id, event.currentTarget)}
          >
            <span className="insight-issue-row-text">
              <strong>{item.title}</strong>
              <span>{issueStatusLabel[item.status]}{item.assignee_name ? ` · ${item.assignee_name}` : ""}</span>
              {issueContexts.has(item.id) && <span className="insight-issue-context">{issueContexts.get(item.id)}</span>}
            </span>
            <ChevronRight size={17} aria-hidden="true" />
          </button>)}</div>
          {!listLoading && !visibleIssues.length && !listError && <div className="insight-case-empty">
            <p>{issueList.length ? "この状況の対応はありません。" : "登録された対応はありません。"}</p>
            {!issueList.length && <button className="text-button" onClick={() => changeTab("groups")}>関連する意見を選ぶ<ArrowRight size={16} /></button>}
          </div>}
        </section>
        {issue && <section ref={issueDetailRef} className="insight-case-detail" aria-label="対応の詳細" onKeyDown={event => { if (event.key === "Escape" && !event.defaultPrevented && !issueBusy) { event.preventDefault(); if (editingIssue) cancelIssueEdit(); else closeIssue(); } }}>
          <div className="insight-case-path">
            <button type="button" className="text-button insight-case-back" disabled={issueBusy} onClick={closeIssue}><ArrowLeft size={16} aria-hidden="true" />対応一覧</button>
            {caseTopicUrl && <a className="text-button insight-case-back" aria-label={caseReturnLabel + "へ戻る"} href={caseTopicUrl} onClick={event => {
              event.preventDefault();
              navigateTo(caseTopicUrl);
            }}><ArrowLeft size={16} aria-hidden="true" />{caseReturnLabel}</a>}
          </div>
          <header className="insight-case-heading">
            <div className="staff-workflow-heading">
              <div>
                <h2 ref={issueDetailHeading} tabIndex={-1}>{issue.title}</h2>
                {issueContexts.has(issue.id) && <p>{issueContexts.get(issue.id)}</p>}
              </div>
              {canEdit && !editingIssue && <StaffToolButton ref={editIssueButton} icon={PencilLine} label="編集" tooltipSide="left" onClick={() => setEditingIssue(true)} />}
            </div>
            {!editingIssue && <dl className="insight-case-facts">
              <div><dt className="sr-only">対応状況</dt><dd>{issueStatusLabel[issue.status]}</dd></div>
              {issue.assignee_name && <div><dt>担当</dt><dd>{issue.assignee_name}</dd></div>}
            </dl>}
          </header>
          <div className="insight-case-body">
            {canEdit && editingIssue ? <form className="insight-issue-form" onSubmit={saveIssue}>
            {issueError && <p className="staff-workflow-error" role="alert">{issueError}</p>}
            <fieldset disabled={issueBusy}>
              <label>対応状況<select ref={issueStatusInput} aria-label="対応状況" value={issueStatus} onChange={e => setIssueStatus(e.target.value)}>{Object.entries(issueStatusLabel).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
              <label>メモ<textarea aria-label="対応メモ" rows={3} value={issueNote} onChange={e => setIssueNote(e.target.value)} maxLength={4000} /></label>
              <details className="case-edit-more">
                <summary>件名・担当</summary>
                <label>件名<input aria-label="対応の件名" required maxLength={160} value={issueTitle} onChange={e => setIssueTitle(e.target.value)} /></label>
                <StaffAssignee value={assigneeId} onChange={setAssigneeId}/>
              </details>
              <div className="insight-case-save staff-workflow-save"><button className="button" disabled={issueBusy || !issueDirty}>{issueBusy ? <LoaderCircle size={17} className="spin" /> : <Check size={17} />}保存</button><button type="button" className="text-button" disabled={issueBusy} onClick={cancelIssueEdit}>キャンセル</button>{issueDirty && <span className="insight-unsaved" role="status">未保存</span>}</div>
            </fieldset>
            </form> : issue.note && <section className="insight-case-memo">
              <h3>メモ</h3>
              <p className="insight-case-note">{issue.note}</p>
            </section>}
            {!editingIssue && <section className="case-sources" aria-labelledby="case-sources-title">
              <h3 id="case-sources-title">関連する意見</h3>
              {issue.source_changes?.some(change => !issue.source_candidates?.some(candidate => candidate.id === change.candidate_id)) &&
                <p className="insight-source-change">見つからない意見があります。登録時の内容は変更履歴で確認できます。</p>}
              {issue.source_candidates?.map(renderCaseSource)}
            </section>}
            {!editingIssue && <IssueHistory key={issue.id} issue={issue} formatDate={insightDate} />}
          </div>
        </section>}
      </div>
    </>}
  </div>;
}
