import {
  useCallback,
  useEffect,
  useRef,
  useState,
  lazy,
  Suspense,
} from "react";
import {
  ArrowRight,
  ChartNoAxesColumn,
  ChevronDown,
  ClipboardCheck,
  ClipboardList,
  Ellipsis,
  ExternalLink,
  FolderClosed,
  LayoutGrid,
  LoaderCircle,
  LogOut,
  MessageCircle,
  Plus,
  Settings2,
  ShieldCheck,
  X,
} from "lucide-react";
import {
  api,
  type Candidate,
  type Conversation,
  type Survey,
} from "../api";

import SurveyPage from "./SurveyPage";
import ReviewPage from "./ReviewPage";
import InsightsPage from "./InsightsPage";
import DevicePage from "../device/DevicePage";
import ResultsPage from "./ResultsPage";
import PurposeStart from "./PurposeStart";
import KnowledgePage from "./KnowledgePage";
import StaffAccounts from "./StaffAccounts";
import FacilityGuide from "./FacilityGuide";
import TopicDisplaySettings from "./TopicDisplaySettings";
import StaffRailButton from "./StaffRailButton";
import { staffRoleLabel, useStaffAccess } from "./StaffAccess";
import { navigateTo } from "../navigation";
import "./staff-shell.css";
import "./staff-navigation.css";

type Page = "results" | "start" | "surveys" | "dialogue" | "review" | "insights" | "device" | "knowledge" | "accounts" | "guide" | "topic-display" | "diagnostics";
const DiagnosticsPage = lazy(() => import("./DiagnosticsPage"));
const accountPages: Page[] = ["accounts", "guide", "topic-display", "diagnostics"];
const managedPages: Page[] = ["start", "surveys", "device", ...accountPages];
const labels: Record<Page, string> = {
  results: "意見",
  start: "収集を始める",
  surveys: "収集設定（上級）",
  dialogue: "会話一覧",
  review: "届いた声",
  insights: "傾向",
  device: "端末設定",
  knowledge: "案内資料",
  accounts: "職員と権限",
  guide: "案内役の設定",
  "topic-display": "分類の表示",
  diagnostics: "運用状況",
};
const primaryNav = [
  { page: "results", label: "意見", icon: LayoutGrid, tab: undefined },
  { page: "insights", label: "対応", icon: ClipboardCheck, tab: "issues" },
  { page: "insights", label: "傾向", icon: ChartNoAxesColumn, tab: "overview" },
  { page: "knowledge", label: "案内資料", icon: FolderClosed, tab: undefined },
] as const;
const analysisTab = () => new URLSearchParams(window.location.search).get("tab");
const pageFromUrl = (): Page => {
  const part = window.location.pathname.split("/")[2];
  if (part === "diagnostics") return part;
  if (part === "conversations") return "dialogue";
  if (part === "overview") return "insights";
  if (part === "surveys" || part === "review" || part === "insights" || part === "device" || part === "results" || part === "start" || part === "knowledge" || part === "accounts" || part === "guide" || part === "topic-display") return part;
  const legacy = new URLSearchParams(window.location.search).get("page");
  return legacy === "surveys" || legacy === "review" ? legacy : "results";
};
export default function AdminApp() {
  const { account, canManage, logout, staffOnly } = useStaffAccess();
  const [page, setPage] = useState<Page>(pageFromUrl),
    [surveys, setSurveys] = useState<Survey[]>([]),
    [surveyId, setSurveyId] = useState(new URLSearchParams(window.location.search).get("survey_id") ?? ""),
    [conversations, setConversations] = useState<Conversation[]>([]),
    [candidates, setCandidates] = useState<Candidate[]>([]),
    [mode, setMode] = useState(""),
    [generationEnabled, setGenerationEnabled] = useState(true),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [notice, setNotice] = useState(""),
    [loadedScope, setLoadedScope] = useState<string | null>(null),
    [loadError, setLoadError] = useState("");
  const [signingOut, setSigningOut] = useState(false);
  const [opsAvailable, setOpsAvailable] = useState(false);
  const [showActions, setShowActions] = useState(false);
  const [insightsTab, setInsightsTab] = useState(analysisTab);
  const deviceRestricted = staffOnly && page === "device";
  const allowedPage = !deviceRestricted && (!managedPages.includes(page) || (canManage && (!accountPages.includes(page) || !!account)));
  const missingSurvey = !!account && !surveyId && ["review", "dialogue", "insights"].includes(page);
  const isVoiceWorkspace = page === "review" || page === "dialogue";
  const reviewScope = page + ":" + surveyId;
  const selectedSurvey = surveys.find((s) => s.id === surveyId);
  const running = useRef(false);
  const actionsMenu = useRef<HTMLDivElement>(null);
  const main = useRef<HTMLElement>(null);
  const actionsButton = useRef<HTMLButtonElement>(null);
  const initialSurveyChoice = useRef(false);
  const refreshRequest = useRef(0);
  const currentSurvey = useRef(surveyId);
  currentSurvey.current = surveyId;
  const navigate = (next: Page, tab?: "issues" | "overview") => {
    if (staffOnly && next === "device" || managedPages.includes(next) && (!canManage || accountPages.includes(next) && !account)) return;
    const u = new URL(window.location.href);
    u.pathname = next === "results" ? "/admin" : next === "dialogue" ? "/admin/conversations" : `/admin/${next}`;
    const atDestination = next === page && (
      next === "results" ? !u.searchParams.has("topic") && !u.searchParams.has("analysis") :
      next === "insights" ? tab === (analysisTab() || "overview") : true
    );
    if (atDestination) {
      if (showActions) actionsButton.current?.focus();
      setShowActions(false);
      return;
    }
    u.hash = "";
    if (next === "insights" && page === "insights") {
      for (const key of ["issue_id", "issue_status", "group_id", "return_to"]) u.searchParams.delete(key);
    } else u.search = "";
    if (surveyId) u.searchParams.set("survey_id", surveyId);
    if (next === "insights" && tab) u.searchParams.set("tab", tab);
    if (!navigateTo(u.href)) return;
    setPage(next);
    setShowActions(false);
    if (showActions) requestAnimationFrame(() => main.current?.focus());
    setError("");
    setNotice("");
  };
  const selectSurvey = (next: string) => {
    const url = new URL(window.location.href);
    url.hash = "";
    for (const key of ["topic", "candidate_id", "conversation_id", "source", "restore", "focus", "return_to", "origin", "issue_id", "group_id", "schema_id", "category", "q"]) url.searchParams.delete(key);
    if (next) url.searchParams.set("survey_id", next);
    else url.searchParams.delete("survey_id");
    navigateTo(url.href);
  };
  useEffect(() => {
    const handleBack = () => {
      setPage(pageFromUrl());
      setInsightsTab(analysisTab());
      setShowActions(false);
      setLoadError("");
      setSurveyId(new URLSearchParams(window.location.search).get("survey_id") ?? "");
    };
    const syncInsightsTab = () => setInsightsTab(analysisTab());
    window.addEventListener("popstate", handleBack);
    window.addEventListener("rdp:navigate", handleBack);
    window.addEventListener("rdp:insights-tab", syncInsightsTab);
    return () => {
      window.removeEventListener("popstate", handleBack);
      window.removeEventListener("rdp:navigate", handleBack);
      window.removeEventListener("rdp:insights-tab", syncInsightsTab);
    };
  }, []);
  useEffect(() => {
    if (!showActions) return;
    const onPointer = (event: PointerEvent) => {
      if (event.target instanceof Node && !actionsMenu.current?.contains(event.target)) setShowActions(false);
    };
    const onEscape = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      event.preventDefault();
      setShowActions(false);
      actionsButton.current?.focus();
    };
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onEscape);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onEscape);
    };
  }, [showActions]);
  useEffect(() => {
    const u = new URL(window.location.href);
    if (surveyId) u.searchParams.set("survey_id", surveyId);
    else u.searchParams.delete("survey_id");
    window.history.replaceState(window.history.state, "", u);
  }, [surveyId]);
  const refresh = useCallback(async () => {
    const request = ++refreshRequest.current;
    const q = surveyId ? "?survey_id=" + encodeURIComponent(surveyId) : "";
    const s = await api<Survey[]>("/surveys");
    if (request !== refreshRequest.current || surveyId !== currentSurvey.current) return;
    setSurveys(s);
    if (account && !surveyId && s.length) {
      setSurveyId(s[0].id);
      return;
    }
    if (page === "results" && !initialSurveyChoice.current) {
      initialSurveyChoice.current = true;
      if (!surveyId && s.length === 1) setSurveyId(s[0].id);
    }
    if (missingSurvey || (page !== "review" && page !== "dialogue")) return;
    const [cs, ca] = await Promise.all([
      api<Conversation[]>("/conversations" + q), api<Candidate[]>("/candidates" + q),
    ]);
    if (request !== refreshRequest.current || surveyId !== currentSurvey.current) return;
    setConversations(cs); setCandidates(ca);
    setLoadedScope(page + ":" + surveyId);
  }, [surveyId, page, account, missingSurvey]);
  useEffect(() => {
    void api<{ ai_mode: string; generation_enabled?: boolean; ops_available?: boolean }>("/health")
      .then(h => {
        setMode(h.ai_mode);
        setGenerationEnabled(h.generation_enabled !== false);
        setOpsAvailable(h.ops_available === true);
      })
      .catch((e) => setError(e.message));
  }, []);
  const loadPage = useCallback(() => {
    let active = true;
    setLoadError("");
    const pendingLoad = refresh();
    const expected = refreshRequest.current;
    void pendingLoad.catch((reason: unknown) => {
      if (!active || expected !== refreshRequest.current) return;
      const message = reason instanceof Error ? reason.message : "データを読み込めませんでした。";
      if (isVoiceWorkspace) setLoadError(message);
      else setError(message);
    });
    return () => { active = false; };
  }, [refresh, isVoiceWorkspace]);
  useEffect(loadPage, [loadPage]);
  const run = async (task: () => Promise<void>) => {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await task();
    } catch (e) {
      setError(e instanceof Error ? e.message : "処理に失敗しました。");
    } finally {
      running.current = false;
      setBusy(false);
    }
  };
  const canSelectSurvey = allowedPage && page !== "device" && page !== "start" && page !== "accounts" && page !== "guide" && page !== "diagnostics";
  async function signOut() {
    if (!logout || signingOut) return;
    setSigningOut(true);
    try { await logout(); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "ログアウトできませんでした。"); }
    finally { setSigningOut(false); }
  }
  return (
    <div className="app-shell staff-shell">
      <a className="staff-skip-link" href="#staff-main">本文へ移動</a>
      <aside className="staff-rail">
        <nav aria-label="職員メニュー">
          {primaryNav.map(({ page: id, label, icon: Icon, tab }) => {
            const active = id === "insights" ? page === id && (tab === "issues" ? insightsTab === "issues" : insightsTab !== "issues")
              : page === id || id === "results" && (page === "review" || page === "dialogue");
            return <StaffRailButton key={label} className="staff-rail-item" label={label}
              aria-current={active ? "page" : undefined} onClick={() => navigate(id, tab)} disabled={busy}>
              <Icon size={20} aria-hidden="true"/>
            </StaffRailButton>;
          })}
        </nav>
        <div className="staff-rail-actions" ref={actionsMenu} onBlur={event => {
          if (event.relatedTarget instanceof Node && !event.currentTarget.contains(event.relatedTarget)) setShowActions(false);
        }}>
          <StaffRailButton className="staff-more-button" label="職員メニューの詳細" tooltipLabel="職員メニュー" showTooltip={!showActions}
            aria-expanded={showActions} aria-controls={showActions ? "staff-more-menu" : undefined}
            ref={actionsButton} onClick={() => setShowActions(open => !open)}>
            {account ? <span className="staff-initial" aria-hidden="true">{Array.from(account.display_name.trim())[0] ?? "職"}</span> : <Ellipsis size={19} aria-hidden="true" />}
          </StaffRailButton>
          {showActions && <section className="staff-more-menu" id="staff-more-menu" aria-label="職員メニューの詳細">
            {account && <div className="staff-user-info"><strong>{account.display_name}</strong><span>{account.facility_name} · {staffRoleLabel[account.role]}</span></div>}
            <div className="staff-more-group">
              <button type="button" aria-current={page === "review" ? "page" : undefined} disabled={busy} onClick={() => navigate("review")}><ClipboardList size={16} aria-hidden="true" />{labels.review}</button>
              <button type="button" aria-current={page === "dialogue" ? "page" : undefined} disabled={busy} onClick={() => navigate("dialogue")}><MessageCircle size={16} aria-hidden="true" />{labels.dialogue}</button>
            </div>
            {canManage && <div className="staff-more-group">
              <button type="button" disabled={busy} onClick={() => navigate("start")}><Plus size={16} aria-hidden="true" />{labels.start}</button>
              <button type="button" disabled={busy} onClick={() => navigate("surveys")}><Settings2 size={16} aria-hidden="true" />{labels.surveys}</button>
              {!staffOnly && <button type="button" disabled={busy} onClick={() => navigate("device")}><Settings2 size={16} aria-hidden="true" />{labels.device}</button>}
              {account && <button type="button" aria-current={page === "guide" ? "page" : undefined} disabled={busy} onClick={() => navigate("guide")}><MessageCircle size={16} aria-hidden="true" />{labels.guide}</button>}
              {account && <button type="button" aria-current={page === "topic-display" ? "page" : undefined} disabled={busy} onClick={() => navigate("topic-display")}><LayoutGrid size={16} aria-hidden="true" />{labels["topic-display"]}</button>}
              {account && <button type="button" disabled={busy} onClick={() => navigate("accounts")}><ShieldCheck size={16} aria-hidden="true" />{labels.accounts}</button>}
              {account && opsAvailable && <button type="button" aria-current={page === "diagnostics" ? "page" : undefined} onClick={() => navigate("diagnostics")}><ChartNoAxesColumn size={16} aria-hidden="true" />{labels.diagnostics}</button>}
            </div>}
            <div className="staff-more-group">
              {!staffOnly && <a href={surveyId ? `/visit/${encodeURIComponent(surveyId)}` : "/visit"}><ExternalLink size={16} aria-hidden="true" />来訪者画面</a>}
              {logout && <button type="button" disabled={signingOut} onClick={() => void signOut()}><LogOut size={16} aria-hidden="true" />ログアウト</button>}
            </div>
          </section>}
        </div>
      </aside>
      <div className="main-shell">
        {page !== "surveys" && <header className="staff-toolbar">
          {canSelectSurvey ? <label className="staff-survey-select">
            <span className="sr-only">対象の調査</span>
            <select aria-label="対象の調査" value={surveyId} disabled={busy} onChange={event => selectSurvey(event.target.value)}>
              {(!account || !surveyId) && <option value="" disabled={!!account}>{page === "results" || account ? "調査を選択" : "すべての調査"}</option>}
              {surveys.map(survey => <option key={survey.id} value={survey.id}>{survey.title}</option>)}
            </select>
            <ChevronDown size={13} aria-hidden="true" />
          </label> : <span className="staff-toolbar-context">{account?.facility_name ?? "地域の声"}</span>}
        </header>}
        <main ref={main} className="staff-main" id="staff-main" tabIndex={-1} data-staff-page={page}>
          {page !== "results" && page !== "insights" && <div className="page-heading"><h1>{labels[page]}</h1></div>}
          {error && (
            <div className="alert error" role="alert">
              <span>{error}</span>
              <button aria-label="エラーを閉じる" onClick={() => setError("")}>
                <X size={17} />
              </button>
            </div>
          )}
          {notice && (
            <div className="alert info" role="status">
              {busy && <LoaderCircle className="spin" size={16} />}
              <span>{notice}</span>
            </div>
          )}
          {!allowedPage && <section className="panel staff-denied">
            <h2>{deviceRestricted && canManage ? "端末設定は来訪者も利用できる接続先で開いてください" : "この操作には管理者権限が必要です"}</h2>
            <button type="button" className="text-button" onClick={() => navigate("results")}>意見へ戻る<ArrowRight size={16} aria-hidden="true" /></button>
          </section>}
          {page === "results" && <ResultsPage key={surveyId} surveyId={surveyId} demoMode={mode === "demo"} generationEnabled={generationEnabled} onStart={canManage ? () => navigate("start") : undefined} />}
          {page === "start" && allowedPage && <PurposeStart surveys={surveys} generationEnabled={generationEnabled} demoMode={mode === "demo"} onCreated={survey => { setSurveys(items => [survey, ...items.filter(item => item.id !== survey.id)]); setSurveyId(survey.id); }} />}
          {page === "accounts" && allowedPage && <StaffAccounts />}
          {page === "diagnostics" && allowedPage && <Suspense fallback={<p role="status">取得しています</p>}><DiagnosticsPage surveys={surveys} /></Suspense>}
          {page === "guide" && allowedPage && account && <FacilityGuide key={account.facility_id} surveys={surveys} selectedSurveyId={surveyId} />}
          {page === "topic-display" && allowedPage && account && <TopicDisplaySettings key={surveyId} surveyId={surveyId} />}
          {page === "knowledge" && <KnowledgePage key={surveyId} survey={selectedSurvey} demoMode={mode === "demo"} />}
          {missingSurvey && <section className="panel staff-denied">
            {page === "insights" && <h1>{insightsTab === "issues" ? "対応" : labels.insights}</h1>}
            <p>対象の調査がありません。</p>
            {canManage && <button type="button" className="text-button" onClick={() => navigate("start")}>収集を始める<ArrowRight size={16} aria-hidden="true" /></button>}
          </section>}
          {page === "surveys" && allowedPage && (
            <SurveyPage
              surveys={surveys}
              selectedSurvey={selectedSurvey}
              setSurveyId={setSurveyId}
              busy={busy}
              generationEnabled={generationEnabled}
              usesAI={mode === "llm"}
              run={run}
              refresh={refresh}
              notice={setNotice}
            />
          )}
          {page === "insights" && !missingSurvey && <InsightsPage surveyId={surveyId} surveys={surveys} />}
          {page === "device" && allowedPage && <DevicePage generationEnabled={generationEnabled}/>}
          {(page === "review" || page === "dialogue") && !missingSurvey && (
            <ReviewPage
              key={reviewScope}
              initialTab={page === "dialogue" ? "conversations" : "opinions"}
              candidates={loadedScope === reviewScope ? candidates : []}
              conversations={loadedScope === reviewScope ? conversations : []}
              loading={loadedScope !== reviewScope && !loadError}
              loadError={loadError}
              retryLoad={loadPage}
              surveys={surveys}
              surveyId={surveyId}
              busy={busy}
              run={run}
              refresh={refresh}
              notice={setNotice}
            />
          )}
        </main>
      </div>
    </div>
  );
}
