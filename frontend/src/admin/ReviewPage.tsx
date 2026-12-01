import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import {
  ArrowDownToLine,
  ArrowLeft,
  History,
  X,
  ChevronRight,
  LoaderCircle,
  MapPin,
  MessageCircle,
  MessagesSquare,
  PencilLine,
} from "lucide-react";
import {
  api,
  ApiResponseError,
  dateLabel,
  informationTypeLabel,
  originLabel,
  statusLabel,
  type Candidate,
  type Conversation,
  type Survey,
} from "../api";
import { Empty, type Common } from "../ui";
import { navigateTo, useUnsavedChanges } from "../navigation";
import ReviewFields from "./ReviewFields";
import ReviewAudit, { ExcludedDetails } from "./ReviewAudit";
import { useStaffAccess } from "./StaffAccess";
import { StaffToolButton, StaffToolLink } from "./StaffToolButton";
import { opsIdentifier, opsReturnTo } from "./opsNavigation";
import { ConversationProcessing } from "./ConversationProcessing";
import "./review.css";
import "./staff-workflow.css";

const editable = (candidate: Candidate | null) =>
  candidate &&
  JSON.stringify({
    item_id: candidate.item_id,
    status: candidate.status,
    category: candidate.category,
    value: candidate.value,
    summary: candidate.summary,
    kind: candidate.kind ?? null,
    location: candidate.location || null,
    location_label: candidate.location_label?.trim() || null,
    sentiment: candidate.sentiment,
    confirmation_points: candidate.confirmation_points ?? [],
    attributes: candidate.attributes ?? [],
  });

type ReviewTab = "opinions" | "conversations";

function exceptionStatus(status: Candidate["status"] | undefined) {
  return status === "on_hold" || status === "rejected" ? status : undefined;
}

function conversationStatusLabel(conversation: Conversation) {
  switch (conversation.status) {
    case "completed": return "対話終了";
    case "closed": return conversation.processing_status === "failed" ? "整理に失敗" : "整理中";
    case "abandoned": return conversation.messages.some((message) => message.role === "user") ? "中断" : "発言前に終了";
    default: return "対話中";
  }
}

function readReviewLocation(initialTab: ReviewTab) {
  const query = new URLSearchParams(window.location.search);
  const view = query.get("view");
  const status = query.get("status") ?? "";
  return {
    status: Object.hasOwn(statusLabel, status) ? status : "",
    category: query.get("category") ?? "",
    location: query.get("location") ?? "",
    tab: view === "conversations" || view === "opinions" ? view : initialTab,
    candidateId: query.get("candidate_id") ?? "",
    conversationId: query.get("conversation_id") ?? "",
    showSource: query.get("source") === "1",
    edit: query.get("edit") === "1",
    returnTo: readReturnTo(query),
  };
}

function readReturnTo(query: URLSearchParams) {
  const target = query.get("return_to") ?? "";
  return /^\/admin\/(insights|results)(\?|$)/.test(target) ? target : opsReturnTo(target);
}

function replaceReviewQuery(values: Record<string, string>) {
  const url = new URL(window.location.href);
  for (const [key, value] of Object.entries(values)) {
    if (value) url.searchParams.set(key, value);
    else url.searchParams.delete(key);
  }
  window.history.replaceState(window.history.state, "", url);
}

export default function ReviewPage({
  candidates,
  conversations,
  surveys,
  surveyId,
  busy,
  run,
  refresh,
  notice,
  initialTab = "opinions",
  loading = false,
  loadError = "",
  retryLoad,
}: Common & {
  candidates: Candidate[];
  conversations: Conversation[];
  surveys: Survey[];
  surveyId: string;
  notice: (message: string) => void;
  initialTab?: ReviewTab;
  loading?: boolean;
  loadError?: string;
  retryLoad?: () => void;
}) {
  const { canEdit } = useStaffAccess();
  const [initial] = useState(() => readReviewLocation(initialTab));
  const [status, setStatus] = useState(initial.status);
  const [category, setCategory] = useState(initial.category);
  const [location, setLocation] = useState(initial.location);
  const [tab, setTab] = useState(initial.tab);
  const [selectedId, setSelectedId] = useState(initial.candidateId);
  const [conversationId, setConversationId] = useState(initial.conversationId);
  const [editing, setEditing] = useState(canEdit && !!initial.candidateId && !!initial.returnTo && initial.edit);
  const [showSource, setShowSource] = useState(initial.showSource);
  const [showTranscript, setShowTranscript] = useState(false);
  const [showAudit, setShowAudit] = useState(false);
  const transcriptId = useId();
  const sourceId = useId();
  const auditId = useId();
  const [draft, setDraft] = useState<Candidate | null>(null);
  const [base, setBase] = useState<Candidate | null>(null);
  const [note, setNote] = useState("");
  const [localError, setLocalError] = useState<{ message: string; conflict?: boolean } | null>(null);
  const [saving, setSaving] = useState(false);
  const [awaitingRefresh, setAwaitingRefresh] = useState<{
    saved: Candidate;
    fields: string | null;
    note: string;
  } | null>(null);
  const pending = useRef(false);
  const mounted = useRef(true);
  const scope = useRef(surveyId);
  scope.current = surveyId;
  const previousSurvey = useRef(surveyId);
  const detailRef = useRef<HTMLElement>(null);
  const detailTitle = useRef<HTMLHeadingElement>(null);
  const sourceTitle = useRef<HTMLHeadingElement>(null);
  const sourceButton = useRef<HTMLButtonElement>(null);
  const auditButton = useRef<HTMLButtonElement>(null);
  const listTitle = useRef<HTMLHeadingElement>(null);
  const editButton = useRef<HTMLButtonElement>(null);
  const focusEditor = () => detailRef.current?.querySelector<HTMLTextAreaElement>(".review-edit-fields textarea")?.focus();
  const restoreEditFocus = useRef(false);
  const opener = useRef<HTMLButtonElement | null>(null);
  const dirty =
    !!draft &&
    (!!note.trim() || editable(draft) !== editable(base) || !!awaitingRefresh);
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  const confirmDiscard = useUnsavedChanges(
    dirty || saving,
    saving
      ? "保存処理中です。画面を移動しても保存が完了する場合があります。移動しますか？"
      : "未保存の変更があります。変更を破棄して移動しますか？",
  );
  const selected = candidates.find((candidate) => candidate.id === selectedId);
  const current = draft ?? selected;
  const hasExcludedDetails = !!(current?.quarantined_attributes?.length || current?.quarantined_confirmation_points?.length
    || Object.keys(current?.field_evidence_issues ?? {}).length);
  const reviewWarnings = current?.review_reasons?.filter((reason) => !hasExcludedDetails || reason.code !== "quarantined_detail") ?? [];
  const hasAdditionalWarning = !!(current?.needs_confirmation && !current.review_reasons?.length
    && !current.validation_issues?.length && !current.confirmation_points?.length && !current.suggested_category);
  const statusOnDetail = exceptionStatus(base?.status ?? current?.status);
  const conversation = conversations.find(
    (item) => item.id === (current?.conversation_id || conversationId),
  );
  useEffect(() => {
    setShowTranscript(false);
    setShowAudit(false);
  }, [current?.id, conversation?.id]);
  const survey = surveys.find((item) => item.id === conversation?.survey_id);
  const schema = survey?.schemas.find((item) => item.id === current?.schema_id);
  const fields = schema?.fields ?? [];
  const locationQuery = location.toLowerCase();
  const filtered = candidates.filter(
    (candidate) =>
      (!status || candidate.status === status) &&
      (!category || candidate.category === category) &&
      (!location ||
        [
          candidate.location_label || candidate.location || "場所未確認",
          candidate.location || "",
        ]
          .some((label) => label.toLowerCase().includes(locationQuery))),
  );
  const filterActive = !!(status || category || location);
  const categories = [...new Set(candidates.map((item) => item.category))];
  const filteredConversations =
    filterActive
      ? conversations.filter((item) =>
          filtered.some((candidate) => candidate.conversation_id === item.id),
        )
      : conversations;
  const nextCandidate =
    filtered[filtered.findIndex((item) => item.id === selectedId) + 1];
  const serverChanged =
    !!base &&
    !!selected &&
    base.id === selected.id &&
    base.revision !== selected.revision;
  const locked = busy || saving;
  useEffect(() => {
    if (locked || editing || loading || !restoreEditFocus.current) return;
    restoreEditFocus.current = false;
    editButton.current?.focus({ preventScroll: true });
  }, [locked, editing, loading]);
  const hasDetail = !!(selectedId || conversationId);
  const returnTo = readReturnTo(new URLSearchParams(window.location.search));
  const returnParams = returnTo ? new URL(returnTo, window.location.origin).searchParams : null;
  const fromOps = returnTo.startsWith("/admin/diagnostics");
  const opsJob = fromOps ? opsIdentifier(new URLSearchParams(window.location.search).get("ops_job")) : "";
  const returnLabel = fromOps ? "運用状況" : returnTo.startsWith("/admin/results")
    ? (returnParams?.get("analysis") === "1" ? "集計" : returnParams?.get("voice") ? "意見" : returnParams?.get("topic") ? "話題" : "意見一覧")
    : (returnParams?.get("tab") === "issues" ? "対応" : "傾向");
  const focused = !!returnTo && (!!selectedId || fromOps && !!conversationId);
  const DetailHeading = focused ? "h1" : "h2";
  const query = new URLSearchParams();
  if (surveyId) query.set("survey_id", surveyId);
  if (status) query.set("status", status);
  if (category) query.set("category", category);
  if (location) query.set("location", location);
  const sourceEvidence = [
    ...(base?.evidence ?? selected?.evidence ?? []),
    ...(draft?.confirmation_points ?? []).flatMap((point) => point.evidence),
  ];
  const sourceMessages =
    conversation?.messages.filter((message) =>
      sourceEvidence.some((evidence) => evidence.message_id === message.id),
    ) ?? [];

  const clearSelection = () => {
    setSelectedId("");
    setConversationId("");
    setDraft(null);
    setBase(null);
    setNote("");
    setLocalError(null);
    setAwaitingRefresh(null);
    setEditing(false);
    setShowSource(false);
    setShowAudit(false);
  };
  const loadDraft = (candidate: Candidate) => {
    setDraft(structuredClone(candidate));
    setBase(structuredClone(candidate));
    setNote("");
    setAwaitingRefresh(null);
    setLocalError(null);
  };
  useEffect(() => {
    if (previousSurvey.current !== surveyId) {
      previousSurvey.current = surveyId;
      clearSelection();
      replaceReviewQuery({ candidate_id: "", conversation_id: "", return_to: "", edit: "" });
    }
  }, [surveyId]);
  useEffect(() => {
    const restore = () => {
      const next = readReviewLocation(initialTab);
      previousSurvey.current = new URLSearchParams(window.location.search).get("survey_id") ?? "";
      clearSelection();
      setStatus(next.status);
      setCategory(next.category);
      setLocation(next.location);
      setTab(next.tab);
      setSelectedId(next.candidateId);
      setConversationId(next.conversationId);
      const startEditing = canEdit && !!next.candidateId && !!next.returnTo && next.edit;
      setEditing(startEditing);
      setShowSource(next.showSource);
    };
    window.addEventListener("popstate", restore);
    window.addEventListener("rdp:navigate", restore);
    return () => {
      window.removeEventListener("popstate", restore);
      window.removeEventListener("rdp:navigate", restore);
    };
  }, [initialTab, canEdit]);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  useEffect(() => {
    if (!selected || pending.current) return;
    if (selected.id !== base?.id || (selected.revision > base.revision && !dirtyRef.current)) {
      loadDraft(selected);
    }
    // A refresh must not replace a draft or a confirmation memo being edited.
  }, [selected?.id, selected?.revision, base?.id]);
  useEffect(() => {
    if (!hasDetail || !detailRef.current) return;
    if (window.matchMedia("(max-width: 980px)").matches) {
      detailRef.current.scrollIntoView({ block: "start", behavior: "instant" });
    }
    detailTitle.current?.focus({ preventScroll: true });
  }, [hasDetail, selectedId, conversationId, current?.id, loading]);
  useEffect(() => {
    if (!editing || !draft?.id || loading) return;
    detailRef.current?.querySelector<HTMLTextAreaElement>(".review-edit-fields textarea")?.focus({ preventScroll: true });
  }, [editing, draft?.id, loading]);
  const choose = (id: string, button: HTMLButtonElement) => {
    if (locked || id === selectedId || !confirmDiscard()) return;
    opener.current = button;
    setSelectedId(id);
    setConversationId("");
    setEditing(false);
    setShowSource(false);
    setAwaitingRefresh(null);
    setLocalError(null);
    replaceReviewQuery({ candidate_id: id, conversation_id: "", source: "", edit: "" });
    const candidate = candidates.find((item) => item.id === id);
    if (candidate) loadDraft(candidate);
  };
  const toggleSource = () => {
    setShowSource(!showSource);
    replaceReviewQuery({ source: showSource ? "" : "1" });
    requestAnimationFrame(() => (showSource ? sourceButton.current : sourceTitle.current)?.focus());
  };
  const toggleAudit = () => {
    setShowAudit(!showAudit);
    requestAnimationFrame(() => (showAudit ? auditButton.current : document.getElementById(auditId))?.focus());
  };
  const changeScope = (action: () => void, query: Record<string, string> = {}) => {
    if (locked || !confirmDiscard()) return;
    clearSelection();
    replaceReviewQuery({ candidate_id: "", conversation_id: "", source: "", edit: "", ...query });
    action();
  };
  const closeDetail = () => changeScope(() => {
    const row = document.getElementById(selectedId ? `review-candidate-${selectedId}` : `review-conversation-${conversationId}`)
      ?? opener.current;
    opener.current = null;
    requestAnimationFrame(() => (row?.isConnected ? row : listTitle.current)?.focus());
  });
  const cancelEditing = () => {
    if (locked || awaitingRefresh || !base || !confirmDiscard()) return;
    loadDraft(base);
    restoreEditFocus.current = true;
    setEditing(false);
    replaceReviewQuery({ edit: "" });
  };
  const update = (key: keyof Candidate, value: unknown) =>
    setDraft((previous) =>
      previous ? { ...previous, [key]: value } : previous,
    );
  const errorText = (error: unknown) =>
    error instanceof Error
      ? error.message
      : "処理できませんでした。入力内容は保持しています。";
  const save = async (advance = false) => {
    if (!canEdit || locked || pending.current || !draft || !dirty || awaitingRefresh) return;
    pending.current = true;
    setSaving(true);
    setLocalError(null);
    const submitted = structuredClone(draft),
      submittedNote = note,
      nextId = advance ? nextCandidate?.id : undefined,
      submittedScope = surveyId;
    try {
      await run(async () => {
        let saved: Candidate | undefined;
        try {
          let value = submitted.value;
          const field = fields.find((item) => item.id === submitted.item_id);
          if (value === null && submitted.item_id !== base?.item_id)
            throw new Error("変更後の項目の値を入力してください。");
          if (field?.type === "number" && value !== null) {
            value = Number(submitted.value);
            if (!String(submitted.value).trim() || !Number.isFinite(value))
              throw new Error("値には数値を入力してください。");
          }
          if (field?.type === "boolean" && value !== null)
            value = String(submitted.value) === "true";
          saved = await api<Candidate>(`/candidates/${submitted.id}`, "PATCH", {
            status: submitted.status,
            item_id: submitted.item_id,
            category: submitted.category,
            ...(value !== null ? { value } : {}),
            summary: submitted.summary,
            ...(submitted.kind ? {kind:submitted.kind} : {}),
            location: submitted.location || null,
            location_label: submitted.location_label?.trim() || null,
            sentiment: submitted.sentiment,
            confirmation_points: submitted.confirmation_points ?? [],
            ...(submitted.attributes ? { attributes: submitted.attributes } : {}),
            note: submittedNote,
            expected_revision: submitted.revision,
          });
          if (!mounted.current || scope.current !== submittedScope) return;
          setDraft((previous) =>
            previous?.id === submitted.id
              ? { ...previous, revision: saved!.revision }
              : previous,
          );
          await refresh();
          if (!mounted.current || scope.current !== submittedScope) return;
          if (nextId) {
            setSelectedId(nextId);
            setConversationId("");
            setEditing(false);
            setShowSource(false);
            replaceReviewQuery({ candidate_id: nextId, conversation_id: "", source: "", edit: "" });
            const next = candidates.find((item) => item.id === nextId);
            if (next) loadDraft(next);
          } else {
            loadDraft(saved);
            if (editing) {
              restoreEditFocus.current = true;
              setEditing(false);
              replaceReviewQuery({ edit: "" });
            }
          }
          notice(nextId ? "保存しました。次の意見を表示します。"
            : submitted.status !== base?.status ? `「${statusLabel[submitted.status]}」に変更しました。` : "変更を保存しました。");
        } catch (error) {
          if (!mounted.current || scope.current !== submittedScope) return;
          if (saved) {
            setAwaitingRefresh({
              saved,
              fields: editable(submitted),
              note: submittedNote,
            });
            setLocalError({
              message: "保存は完了しましたが、一覧を更新できませんでした。入力を保持しています。一覧を再読み込みしてください。",
            });
          } else {
            setLocalError({
              message: errorText(error),
              conflict: error instanceof ApiResponseError && error.status === 409,
            });
          }
        }
      });
    } finally {
      pending.current = false;
      setSaving(false);
    }
  };
  const refreshSaved = async () => {
    if (locked || pending.current || !awaitingRefresh) return;
    pending.current = true;
    setSaving(true);
    const acknowledged = awaitingRefresh;
    try {
      await refresh();
      if (editable(draft) === acknowledged.fields && note === acknowledged.note)
        loadDraft(acknowledged.saved);
      else {
        setBase(acknowledged.saved);
        setAwaitingRefresh(null);
        setLocalError(null);
      }
      notice("保存済みの内容を一覧へ反映しました。");
    } catch (error) {
      setLocalError({
        message: `一覧を更新できません。入力と保存済みの状態は保持しています。${errorText(error)}`,
      });
    } finally {
      pending.current = false;
      setSaving(false);
    }
  };
  const reloadCandidate = async () => {
    if (locked || pending.current || !current || !confirmDiscard()) return;
    pending.current = true;
    setSaving(true);
    try {
      const all = await api<Candidate[]>(
        `/candidates?${surveyId ? new URLSearchParams({ survey_id: surveyId }) : ""}`,
      );
      const latest = all.find((item) => item.id === current.id);
      if (!latest)
        throw new Error(
          "この声を再取得できませんでした。入力は保持しています。",
        );
      loadDraft(latest);
      await refresh();
      notice("最新の保存内容を読み込みました。");
    } catch (error) {
      setLocalError({ message: errorText(error), conflict: true });
    } finally {
      pending.current = false;
      setSaving(false);
    }
  };
  const highlight = (text: string, messageId: string): ReactNode => {
    const ranges = sourceEvidence
      .filter(
        (item) =>
          item.message_id === messageId &&
          item.quote &&
          text.includes(item.quote),
      )
      .map((item) => ({
        start: text.indexOf(item.quote),
        end: text.indexOf(item.quote) + item.quote.length,
      }))
      .sort((a, b) => a.start - b.start);
    const merged: { start: number; end: number }[] = [];
    for (const range of ranges) {
      const last = merged.at(-1);
      if (last && range.start <= last.end)
        last.end = Math.max(last.end, range.end);
      else merged.push({ ...range });
    }
    const pieces: ReactNode[] = [];
    let cursor = 0;
    for (const range of merged) {
      pieces.push(text.slice(cursor, range.start));
      pieces.push(
        <mark key={range.start}>{text.slice(range.start, range.end)}</mark>,
      );
      cursor = range.end;
    }
    pieces.push(text.slice(cursor));
    return <>{pieces}</>;
  };
  const message = (
    item: NonNullable<typeof conversation>["messages"][number],
    withHighlight = true,
    showSpeaker = true,
  ) => (
    <div
      className={`source-message ${item.role}${sourceEvidence.some((evidence) => evidence.message_id === item.id) ? " evidence-source" : ""}`}
      key={item.id}
    >
      {showSpeaker && <span>{item.role === "user" ? "来訪者" : "案内役"}</span>}
      <blockquote><p>{withHighlight ? highlight(item.text, item.id) : item.text}</p></blockquote>
    </div>
  );

  return (
    <section className={`review-product staff-workflow${hasDetail ? " has-selected-voice" : ""}${focused ? " review-focused" : ""}`} aria-label="意見と会話" aria-busy={locked || loading}>
      {returnTo && (
        <a
          className="text-button insights-return"
          aria-label={returnLabel + "へ戻る"}
          href={returnTo}
          onClick={(event) => {
            if (!event.ctrlKey && !event.metaKey && !event.shiftKey) {
              event.preventDefault();
              if (navigateTo(returnTo)) notice("");
            }
          }}
        >
          <ArrowLeft size={16} aria-hidden="true" />
          {returnLabel}
        </a>
      )}
      {!focused && <><div className="review-toolbar">
        <div className="segmented" aria-label="表示する情報">
          <button
            className={tab === "opinions" ? "active" : ""}
            aria-pressed={tab === "opinions"}
            onClick={() => tab !== "opinions" && changeScope(() => setTab("opinions"), { view: "opinions" })}
          >
            声
          </button>
          <button
            className={tab === "conversations" ? "active" : ""}
            aria-pressed={tab === "conversations"}
            onClick={() => tab !== "conversations" && changeScope(() => setTab("conversations"), { view: "conversations" })}
          >
            会話
          </button>
        </div>
        {tab === "opinions" && <StaffToolLink
          label="CSV出力" icon={ArrowDownToLine} tooltipSide="left"
          href={`/api/export.csv?${query}`}
          download
        />}
      </div>
      <details className="review-filter-options" open={filterActive || undefined}>
        <summary>絞り込み</summary>
        <div className="review-filters">
          <label>
            分類
            <select
              aria-label="話題で絞り込み"
              value={category}
              disabled={locked}
              onChange={(event) =>
                changeScope(() => setCategory(event.target.value), { category: event.target.value })
              }
            >
              <option value="">すべての分類</option>
              {[...new Set([...categories, ...(category ? [category] : [])])].map(
                (value) => (
                  <option key={value}>{value}</option>
                ),
              )}
            </select>
          </label>
          <label>
            場所
            <input
              aria-label="場所で絞り込み"
              value={location}
              disabled={locked}
              onChange={(event) =>
                changeScope(() => setLocation(event.target.value), { location: event.target.value })
              }
              placeholder="場所を検索"
            />
          </label>
          <label>
            確認状態
            <select
              aria-label="確認状態で絞り込み"
              value={status}
              disabled={locked}
              onChange={(event) =>
                changeScope(() => setStatus(event.target.value), { status: event.target.value })
              }
            >
              <option value="">すべての状態</option>
              {Object.entries(statusLabel).map(([value, label]) => (
                <option value={value} key={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          {filterActive && <button className="text-button review-clear" disabled={locked} onClick={() => changeScope(() => {
            setStatus("");
            setCategory("");
            setLocation("");
          }, { status: "", category: "", location: "" })}>絞り込みを解除</button>}
        </div>
      </details></>}
      <div
        className={`review-layout ${hasDetail ? "has-detail" : ""}`}
      >
        {!focused && <section
          className="review-list"
          aria-label={tab === "opinions" ? "意見の一覧" : "会話の一覧"}
        >
          <div className="panel-heading">
            <h2 ref={listTitle} tabIndex={-1}>{tab === "opinions" ? "意見の一覧" : "会話の一覧"}</h2>
            {!loading && !loadError && <span className="review-count">
              {tab === "opinions" ? `${filtered.length} 件` : `${filteredConversations.length} 会話`}
            </span>}
          </div>
          <div className="candidate-list">
            {loading ? (
              <p className="review-list-state" role={hasDetail ? undefined : "status"}><LoaderCircle size={17} className="spin" aria-hidden="true" />一覧を読み込み中</p>
            ) : loadError ? (
              <div className="review-list-state review-list-error">
                <p role={hasDetail ? undefined : "alert"}>一覧を読み込めませんでした。{!hasDetail && loadError}</p>
                {retryLoad && !hasDetail && <button className="button secondary" onClick={retryLoad}>再読み込み</button>}
              </div>
            ) : tab === "opinions" ? (
              filtered.length ? (
                filtered.map((item) => (
                  <button
                    key={item.id}
                    id={`review-candidate-${item.id}`}
                    onClick={(event) => choose(item.id, event.currentTarget)}
                    disabled={locked}
                    className={`candidate-row ${selectedId === item.id ? "selected" : ""}`}
                    aria-pressed={selectedId === item.id}
                  >
                    <span className="review-row-content">
                      <strong>{item.summary}</strong>
                      {(item.location_label || item.location) && <span className="review-row-attributes">
                        <span><MapPin size={14} aria-hidden="true" />{item.location_label || item.location}</span>
                      </span>}
                    </span>
                    {exceptionStatus(item.status) && <span className={`review-row-status status-${item.status}`}>{statusLabel[item.status]}</span>}
                    <ChevronRight size={16} aria-hidden="true" />
                  </button>
                ))
              ) : (
                <Empty title={filterActive ? "条件に合う声がありません" : "まだ声が届いていません"}>
                  {filterActive ? "絞り込み条件を変えてください。" : "会話の整理が完了すると表示されます。"}
                </Empty>
              )
            ) : filteredConversations.length ? (
              filteredConversations.map((item) => (
                <button
                  key={item.id}
                  id={`review-conversation-${item.id}`}
                  disabled={locked}
                  aria-pressed={conversationId === item.id}
                  className={`candidate-row ${conversationId === item.id ? "selected" : ""}`}
                  onClick={(event) => {
                    if (conversationId === item.id) return;
                    const button = event.currentTarget;
                    changeScope(() => {
                      opener.current = button;
                      setConversationId(item.id);
                    }, { conversation_id: item.id });
                  }}
                >
                  <span className="review-row-content">
                    <strong>{item.messages.find((value) => value.role === "user")?.text || "まだ発言がありません"}</strong>
                    <span className="review-row-attributes"><time dateTime={item.created_at}>{dateLabel(item.created_at)}</time><span>{item.candidates.length} 件の声</span></span>
                  </span>
                  <span className={`review-row-status status-${item.status === "completed" ? "confirmed" : "pending"}`}>
                    {conversationStatusLabel(item)}
                  </span>
                  <ChevronRight size={16} aria-hidden="true" />
                </button>
              ))
            ) : (
              <Empty title={filterActive ? "条件に合う会話がありません" : "会話はまだありません"}>
                {filterActive ? "絞り込み条件を変えてください。" : "来訪者との対話が保存されると表示します。"}
              </Empty>
            )}
          </div>
        </section>}
        {hasDetail && (
          <section
            ref={detailRef}
            className="review-detail"
            aria-label="意見の詳細"
            aria-busy={loading || saving}
            onKeyDown={(event) => {
              if (event.key !== "Escape" || event.defaultPrevented || locked || !focused) return;
              event.preventDefault();
              if (showAudit && document.getElementById(auditId)?.closest("section")?.contains(document.activeElement)) toggleAudit();
              else if (showSource && document.getElementById(sourceId)?.contains(document.activeElement)) toggleSource();
              else if (editing) cancelEditing();
              else navigateTo(returnTo);
            }}
          >
            <div className="panel-heading staff-workflow-heading">
              <DetailHeading className="review-detail-title" ref={detailTitle} tabIndex={-1}>
                {editing ? "意見を修正" : selectedId ? "意見の詳細" : "会話の内容"}
              </DetailHeading>
              <div className="review-heading-actions">
                {current && draft && <>
                  <StaffToolButton label="来訪者の発言" icon={MessageCircle} tooltipSide="bottom" ref={sourceButton}
                    aria-expanded={showSource} aria-controls={sourceId} onClick={toggleSource}/>
                  <StaffToolButton label="変更履歴" icon={History} tooltipSide="bottom" ref={auditButton}
                    aria-expanded={showAudit} aria-controls={auditId} onClick={toggleAudit}/>
                </>}
                {!focused && <button
                  className="text-button review-detail-close"
                  aria-label="一覧へ戻る"
                  disabled={locked}
                  onClick={closeDetail}
                >
                  <ArrowLeft size={16} aria-hidden="true" />一覧
                </button>}
              </div>
            </div>
            {loading ? (
              <p className="review-list-state" role="status"><LoaderCircle size={17} className="spin" aria-hidden="true" />原文を読み込み中</p>
            ) : loadError ? (
              <div className="review-list-state review-list-error">
                <p role="alert">原文を読み込めませんでした。{loadError}</p>
                {retryLoad && <button className="button secondary" onClick={retryLoad}>再読み込み</button>}
              </div>
            ) : current && draft ? (
              <>
                {(localError || serverChanged) && (
                  <div className="review-save-error" role="alert">
                    <p>
                      {localError?.message ||
                        "ほかの更新があります。入力は保持しています。保存前に最新の内容を確認してください。"}
                    </p>
                    {awaitingRefresh ? (
                      <button
                        className="button secondary"
                        disabled={locked}
                        onClick={() => void refreshSaved()}
                      >
                        一覧を再読み込み
                      </button>
                    ) : serverChanged || localError?.conflict ? (
                      <button
                        className="text-button"
                        disabled={locked}
                        onClick={() => void reloadCandidate()}
                      >
                        入力を破棄して最新の内容を読み込む
                      </button>
                    ) : (
                      <p>入力を保持しています。内容と接続を確認して、もう一度保存できます。</p>
                    )}
                  </div>
                )}
                {showAudit && <ReviewAudit candidate={base ?? current} id={auditId} onClose={toggleAudit}
                  context={[survey?.title, schema && `収集設定 第${schema.version}版`].filter(Boolean).join(" · ")} />}
                <div className={`review-workbench ${editing ? "is-editing" : ""}${showSource ? " has-source" : ""}`}>
                  <div className="proposal-column">
                    {!editing && <div className="review-read-summary">
                      <p className="review-summary-text">{current.summary}</p>
                      <div className="review-summary-meta">
                        {statusOnDetail && <span>{statusLabel[statusOnDetail]}</span>}
                        <span>{current.human_review === "edited" ? "職員による修正"
                          : current.origin === "llm" ? "AIがまとめた意見" : originLabel(current.origin)}</span>
                      </div>
                      {canEdit && <StaffToolButton label="修正する" icon={PencilLine} tooltipSide="right" ref={editButton} disabled={locked} onClick={() => {
                        setEditing(true);
                      }}/>}
                      <details className="review-extra review-facts">
                        <summary>分類・場所など</summary>
                        <dl>
                          <div><dt>分類</dt><dd>{current.category}</dd></div>
                          {(current.location_label || current.location) && <div><dt>場所</dt><dd>{current.location_label || current.location}
                            {(current.location_label || current.checked_field_sources?.location === "staff_edit") && "（職員設定）"}</dd></div>}
                          {current.information_type && <div><dt>発言の種類</dt><dd>{informationTypeLabel[current.information_type] || current.information_type}</dd></div>}
                          {current.attributes?.filter((attribute) => attribute.name !== "location").map((attribute) => (
                            <div key={attribute.name}>
                              <dt>{attribute.label}</dt>
                              <dd>{typeof attribute.value === "boolean" ? (attribute.value ? "はい" : "いいえ") : attribute.value}{attribute.unit}{attribute.approximate ? "（おおよそ）" : ""}</dd>
                            </div>
                          ))}
                        </dl>
                      </details>
                    </div>}
                    {!!(reviewWarnings.length || draft.validation_issues?.length || draft.suggested_category || hasAdditionalWarning) && (
                      <details className="review-extra review-checks">
                        <summary>確認したい点</summary>
                        <ul>
                          {reviewWarnings.map(reason => <li key={reason.code}>{reason.message}</li>)}
                          {draft.validation_issues?.map((issue, index) => <li key={index}>{issue}</li>)}
                          {draft.suggested_category && <li>分類の候補は「{draft.suggested_category}」です。</li>}
                          {hasAdditionalWarning && <li>発言から確かめられなかった点があります。</li>}
                        </ul>
                      </details>
                    )}
                    <ExcludedDetails candidate={current} />
                    {editing && <ReviewFields
                      draft={draft}
                      base={base}
                      candidates={candidates}
                      schema={schema}
                      messages={conversation?.messages ?? []}
                      locked={locked}
                      statusLocked={!!awaitingRefresh}
                      note={note}
                      update={update}
                      setDraft={setDraft}
                      setNote={setNote}
                      actions={
                        <div className="review-actions staff-workflow-save">
                          <button type="button" className="button" disabled={locked || !!awaitingRefresh || !dirty} onClick={() => void save()}>
                            {saving && <LoaderCircle className="spin" size={17} aria-hidden="true" />}保存
                          </button>
                          {!focused && nextCandidate && <button type="button"
                            className="button secondary"
                            disabled={locked || !!awaitingRefresh || !dirty}
                            onClick={() => void save(true)}
                          >
                            保存して次へ
                          </button>}
                          <button type="button" className="text-button" disabled={locked || !!awaitingRefresh} onClick={cancelEditing}>キャンセル</button>
                          {dirty && <span className="review-draft-indicator">未保存</span>}
                        </div>
                      }
                    />}
                  </div>
                  {showSource && <aside className="source-column" id={sourceId} aria-labelledby={sourceId + "-title"}>
                    <div className="review-aside-heading">
                      <h3 id={sourceId + "-title"} ref={sourceTitle} tabIndex={-1}>{showTranscript ? "会話の全文" : "来訪者の発言"}</h3>
                      <StaffToolButton label="発言を閉じる" icon={X} onClick={toggleSource}/>
                    </div>
                    {!showTranscript && <div className="source-messages">
                      {sourceMessages.length ? (
                        sourceMessages.map((item) => message(item, true, item.role !== "user"))
                      ) : (
                        <p className="review-warning">
                          この意見に対応する発言を表示できません。
                        </p>
                      )}
                    </div>}
                    {!!conversation?.messages.length && <StaffToolButton
                      label={showTranscript ? "引用に戻る" : "会話の全文"} icon={MessagesSquare} tooltipSide="right"
                      aria-expanded={showTranscript} aria-controls={transcriptId} onClick={() => setShowTranscript(!showTranscript)}/>}
                    <div className="source-messages" id={transcriptId} hidden={!showTranscript}>
                      {showTranscript && conversation?.messages.map((item) => message(item))}
                    </div>
                    {editing && <span className="review-source-jump">
                      <StaffToolButton label="修正欄に戻る" icon={PencilLine} tooltipSide="right" onClick={() => {
                        setShowSource(false);
                        replaceReviewQuery({ source: "" });
                        requestAnimationFrame(focusEditor);
                      }}/>
                    </span>}
                  </aside>}
                </div>

              </>
            ) : conversation && conversationId ? (
              <div className="review-conversation-content">
                {opsJob && <ConversationProcessing key={`${conversationId}/${opsJob}`} jobId={opsJob} surveyId={surveyId} conversationId={conversationId} refresh={refresh} />}
                <div className="source-messages">
                  {conversation?.messages.map((item) => message(item, false))}
                </div>
                {!!conversation.candidates.length && <h3>整理した意見</h3>}
                {conversation.candidates.map((item) => (
                  <button
                    className="related-candidate"
                    key={item.id}
                    onClick={(event) => choose(item.id, event.currentTarget)}
                  >
                    <span>{item.summary}</span>
                    {exceptionStatus(item.status) && <small className={`review-row-status status-${item.status}`}>{statusLabel[item.status]}</small>}
                    <ChevronRight size={17} aria-hidden="true" />
                  </button>
                ))}
              </div>
            ) : <Empty title="この声を表示できません">対象の調査と絞り込みを確認してください。</Empty>}
          </section>
        )}
      </div>
    </section>
  );
}
