import { useEffect, useId, useMemo, useRef, useState } from 'react';
import {
  ArrowLeft, ArrowRight, ChevronRight, History, LoaderCircle, MessageSquareQuote, Pencil,
  Search, SlidersHorizontal, ThumbsDown, ThumbsUp, X,
} from 'lucide-react';
import { api, ApiResponseError, originLabel } from '../api';
import { navigateTo } from '../navigation';
import { OpinionCaseDialog, OpinionSourcePanel } from './OpinionDialogs';
import { StaffToolButton, StaffToolLink } from './StaffToolButton';
import OpinionOrganize from './OpinionOrganize';
import { OpinionActions } from './OpinionActions';
import { ratingVoices, type OpinionRating } from './opinionBrowse';
import { applyTopicDisplay, opinionTopics, searchTopics, topicDisplayTitles, type OpinionTopic, type OpinionVoice } from './opinionTopics';
import type { TopicSection, VoiceResults } from './ResultsPage';
import { useStaffAccess } from './StaffAccess';
import { topicDisplayFor, topicIcons, type SurveyDisplay } from './topicDisplay';
import './opinions.css';

const filters: Record<TopicSection, string> = { all: 'すべて', concern: '困りごと・要望', positive: '良かった点', inquiry: '質問', other: 'その他' };
const periods = { all: '全期間', '7': '直近7日', '30': '直近30日' };
const shortPeriods = { all: '全期間', '7': '7日', '30': '30日' };
const periodOrder = ['all', '7', '30'] as const;
const RESULTS_POLL_INTERVAL = 3000;
const RESULTS_REQUEST_TIMEOUT = 15000;
type Period = keyof typeof periods;
const ratings = { positive: { label: '良かった点', icon: ThumbsUp }, concern: { label: '悪かった点', icon: ThumbsDown } } as const;
const ratingOrder: OpinionRating[] = ['positive', 'concern'];
type Scope = { period: Period; origin: string; schema: string; section: TopicSection; query: string; topic: string; rating: OpinionRating | ''; voice: string; fromTop: boolean };
type ResultsSnapshot = {
  key: string;
  data: VoiceResults;
  updating: boolean;
  seen: ReadonlySet<string>;
  arrivals: ReadonlySet<string>;
};
type ResultsConnection = { key: string; state: 'failed' | 'retrying' | 'unavailable' };

function updateSnapshot(key: string, result: VoiceResults, previous?: ResultsSnapshot): ResultsSnapshot {
  const current = previous?.key === key ? previous : undefined;
  if (result.state === 'updating') {
    return { key, data: current?.data ?? result, updating: true,
      seen: current?.seen ?? new Set(), arrivals: current?.arrivals ?? new Set() };
  }

  const baseline = current?.data.state !== 'updating' && current?.data.scope.origin === result.scope.origin
    ? current : undefined;
  if (baseline && baseline.data.fingerprint === result.fingerprint) {
    return { ...baseline, data: result, updating: false };
  }

  const seen = new Set(baseline?.seen);
  const arrivals = new Set(baseline?.arrivals);
  for (const topic of [...result.topics, ...(result.inquiry_topics ?? [])]) {
    for (const id of topic.candidate_ids) {
      if (baseline && !seen.has(id)) arrivals.add(id);
      seen.add(id);
    }
  }
  return { key, data: result, updating: false, seen, arrivals };
}

function readScope(): Scope {
  const params = new URLSearchParams(window.location.search);
  const period = params.get('period') || '';
  const section = params.get('section') || '';
  const rating = params.get('rating');
  return {
    period: Object.hasOwn(periods, period) ? period as Period : 'all',
    section: Object.hasOwn(filters, section) ? section as TopicSection : 'all',
    origin: params.get('origin') || '',
    schema: params.get('schema_id') || '',
    query: (params.get('q') || '').slice(0, 120),
    topic: params.get('topic') || '',
    rating: !params.get('topic') && (rating === 'positive' || rating === 'concern') ? rating : '',
    voice: params.get('voice') || '',
    fromTop: params.get('from') === 'top' && !!params.get('voice'),
  };
}

function scopeQuery(surveyId: string, scope: Scope) {
  const params = new URLSearchParams({ survey_id: surveyId });
  if (scope.period !== 'all') params.set('period', scope.period);
  if (scope.section !== 'all') params.set('section', scope.section);
  if (scope.origin) params.set('origin', scope.origin);
  if (scope.schema) params.set('schema_id', scope.schema);
  if (scope.query) params.set('q', scope.query);
  if (scope.topic) params.set('topic', scope.topic);
  if (scope.rating) params.set('rating', scope.rating);
  if (scope.voice) params.set('voice', scope.voice);
  if (scope.voice && scope.fromTop) params.set('from', 'top');
  return params;
}

function resultsQuery(surveyId: string, { period, origin, schema }: Scope) {
  const params = new URLSearchParams({ survey_id: surveyId });
  if (origin) params.set('origin', origin);
  if (schema) params.set('schema_id', schema);
  if (period !== 'all') {
    const last = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Tokyo' }).format(new Date());
    const first = new Date(last + 'T12:00:00Z');
    first.setUTCDate(first.getUTCDate() - Number(period) + 1);
    params.set('date_from', first.toISOString().slice(0, 10));
    params.set('date_to', last);
  }
  return params.toString();
}

function voiceKind(voice: OpinionVoice) {
  if (voice.section === 'inquiry') return '質問';
  if (voice.information_type === 'improvement_request' || ['request', 'improvement_request'].includes(voice.kind ?? '')) return '要望';
  if (voice.section === 'concern') return '困りごと';
  if (voice.section === 'positive') return '良かった点';
  return '';
}

function TopicMarker({ topic }: { topic: OpinionTopic }) {
  const key = topic.icon && Object.hasOwn(topicIcons, topic.icon) ? topic.icon : 'default';
  const Icon = topicIcons[key].icon;
  return <span className="opinion-marker" data-icon={key}><Icon strokeWidth={1.7} aria-hidden="true"/></span>;
}

export default function OpinionsPage({ surveyId, onStart }: { surveyId: string; onStart?: () => void }) {
  const { canEdit, account } = useStaffAccess();
  const [scope, setScope] = useState(readScope);
  const [searchOpen, setSearchOpen] = useState(() => !!readScope().query);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [response, setResponse] = useState<ResultsSnapshot>();
  const [connection, setConnection] = useState<ResultsConnection>();
  const [refresh, setRefresh] = useState(0);
  const handledRefresh = useRef(refresh);
  const [pageSize, setPageSize] = useState(12);
  const [sourceVoiceId, setSourceVoiceId] = useState<string | null>(null);
  const sourceOpener = useRef<HTMLElement | null>(null);
  const [caseVoice, setCaseVoice] = useState<OpinionVoice | null>(null);
  const [savedCase, setSavedCase] = useState<{ id: string; voiceId: string } | null>(null);
  const [organizing, setOrganizing] = useState<{ topic: OpinionTopic; themeId?: string; voice?: OpinionVoice } | null>(null);
  const [organizeNotice, setOrganizeNotice] = useState('');
  const [voiceLimit, setVoiceLimit] = useState(12);
  const [customDisplay, setCustomDisplay] = useState<SurveyDisplay | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const searchOpener = useRef<HTMLButtonElement>(null);
  const filterOpener = useRef<HTMLButtonElement>(null);
  const filterArea = useRef<HTMLDivElement>(null);
  const filterId = useId();
  const searchId = useId();
  const pendingFocus = useRef(true);
  const query = resultsQuery(surveyId, scope);
  const resultKey = JSON.stringify([account?.id, account?.facility_id, query]);
  const snapshot = response?.key === resultKey ? response : undefined;
  const data = snapshot?.data;
  const updating = !!snapshot?.updating;
  const connectionState = connection?.key === resultKey ? connection.state : undefined;
  const retrying = connectionState === 'retrying';
  const error = connectionState === 'failed' || connectionState === 'unavailable';

  useEffect(() => {
    if (!surveyId || !account) return;
    const controller = new AbortController();
    void api<SurveyDisplay>(topicDisplayFor(surveyId), 'GET', undefined, controller.signal)
      .then(result => { if (!controller.signal.aborted && result.survey_id === surveyId) setCustomDisplay(result); })
      .catch(() => {
        // The saved opinions still open with their existing titles and the standard icon.
        if (!controller.signal.aborted) setCustomDisplay(null);
      });
    return () => controller.abort();
  }, [account?.id, surveyId]);

  useEffect(() => {
    function read() {
      const next = readScope();
      pendingFocus.current = true;
      setSourceVoiceId(null);
      setCaseVoice(null);
      setSavedCase(null);
      setOrganizing(null);
      setOrganizeNotice('');
      setFiltersOpen(false);
      setScope(next);
      setSearchOpen(!!next.query);
      setPageSize(window.history.state?.opinionTopicLimit || 12);
      setVoiceLimit(window.history.state?.opinionVoiceLimit || 12);
    }
    window.addEventListener('popstate', read);
    window.addEventListener('rdp:navigate', read);
    return () => {
      window.removeEventListener('popstate', read);
      window.removeEventListener('rdp:navigate', read);
    };
  }, []);

  useEffect(() => {
    if (!filtersOpen) return;
    function dismiss(event: PointerEvent) {
      if (event.target instanceof Node && !filterArea.current?.contains(event.target)) setFiltersOpen(false);
    }
    document.addEventListener('pointerdown', dismiss);
    return () => document.removeEventListener('pointerdown', dismiss);
  }, [filtersOpen]);

  const topics = useMemo(() => {
    const base = data ? opinionTopics(data) : [];
    return account && customDisplay?.survey_id === surveyId ? applyTopicDisplay(base, customDisplay.schemas) : base;
  }, [data, account, customDisplay, surveyId]);
  const titles = useMemo(() => topicDisplayTitles(topics), [topics]);
  const filtered = useMemo(() => searchTopics(topics, scope.section, scope.query, titles), [topics, scope.section, scope.query, titles]);
  const byRating = useMemo(() => ratingVoices(filtered), [filtered]);
  const active = filtered.find(topic => topic.id === scope.topic)
    || filtered.find(topic => topic.aliases.includes(scope.topic));
  const listVoices = scope.rating ? byRating[scope.rating] : active?.voices ?? [];
  const listTitle = scope.rating ? ratings[scope.rating].label : active ? titles.get(active.id) ?? active.title : '話題';
  const inList = !!(scope.topic || scope.rating);
  const atTop = !inList && !scope.voice;
  // A correction can change an opinion's rating or topic. Keep its stable ID
  // open while the source list follows the latest filtered results.
  const voiceTopic = active?.voices.some(item => item.id === scope.voice) ? active
    : topics.find(topic => topic.voices.some(item => item.id === scope.voice));
  const voice = voiceTopic?.voices.find(item => item.id === scope.voice);
  const pausePolling = !!voice || !!organizing;
  const currentVoices = inList ? listVoices : filtered.flatMap(topic => topic.voices);
  const newVoiceCount = new Set(currentVoices.filter(item => snapshot?.arrivals.has(item.id)).map(item => item.id)).size;

  useEffect(() => {
    const requested = handledRefresh.current !== refresh;
    handledRefresh.current = refresh;
    if (!surveyId || (pausePolling && !requested)) return;

    let stopped = false;
    let unavailable = false;
    let nextPoll: number | undefined;
    let request: AbortController | undefined;

    async function load() {
      if (request || unavailable || (document.hidden && !requested)) return;
      const controller = new AbortController();
      request = controller;
      const deadline = window.setTimeout(() => controller.abort(), RESULTS_REQUEST_TIMEOUT);
      try {
        const result = await api<VoiceResults>('/results?' + query, 'GET', undefined, controller.signal);
        if (!stopped) {
          setResponse(previous => updateSnapshot(resultKey, result, previous));
          setConnection(undefined);
        }
      } catch (reason) {
        if (!stopped) {
          unavailable = reason instanceof ApiResponseError && [401, 403, 404].includes(reason.status);
          if (unavailable) setResponse(undefined);
          setConnection({ key: resultKey, state: unavailable ? 'unavailable' : 'failed' });
        }
      } finally {
        window.clearTimeout(deadline);
        request = undefined;
        if (!stopped && !unavailable && !document.hidden && !pausePolling) {
          nextPoll = window.setTimeout(load, RESULTS_POLL_INTERVAL);
        }
      }
    }

    function onVisibilityChange() {
      window.clearTimeout(nextPoll);
      if (!document.hidden) void load();
    }

    void load();
    if (!pausePolling) document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      stopped = true;
      window.clearTimeout(nextPoll);
      request?.abort();
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [query, pausePolling, refresh, resultKey, surveyId]);

  const activeTheme = data?.themes?.find(theme => theme.id === active?.id && !theme.hidden);
  const mainTopics = filtered.filter(topic => !topic.tentative);
  const possibleTopics = filtered.filter(topic => topic.tentative);
  const displayTitle = (topic: OpinionTopic) => titles.get(topic.id) ?? topic.title;
  const focusTarget = new URLSearchParams(window.location.search).get('focus');
  const bookmark = window.history.state?.opinionBookmark;
  const focusId = focusTarget || bookmark?.id || '';
  const returnVoiceIndex = listVoices.findIndex(item => focusId === 'opinion-voice-' + item.id || focusId === 'opinion-edit-' + item.id);
  const topicFocusIndex = (items: OpinionTopic[]) => items.findIndex(item => focusId === 'opinion-topic-' + item.id);
  const visibleTopicCount = Math.max(pageSize, topicFocusIndex(mainTopics) + 1, topicFocusIndex(possibleTopics) + 1);
  const visibleVoiceCount = Math.max(voiceLimit, returnVoiceIndex + 1);
  const sourceOpen = !!voice && voice.id === sourceVoiceId && !!voice.evidence.length;
  const criticalReports = data?.exceptions.filter(item => item.reasons.some(reason => reason.code === 'critical_report')) || [];

  useEffect(() => {
    if (!data || data.state === 'updating' || !pendingFocus.current) return;
    pendingFocus.current = false;
    if (atTop && !focusId) return;
    const target = (focusId && document.getElementById(focusId)) || heading.current;
    if (bookmark && Number.isFinite(bookmark.y)) window.scrollTo({ top: bookmark.y, behavior: 'instant' });
    if (target && target !== heading.current) {
      const disclosure = target.closest('details');
      if (disclosure) disclosure.open = true;
      target.scrollIntoView({ block: 'nearest' });
    }
    target?.focus({ preventScroll: true });
  }, [data, atTop, focusId, bookmark, scope.voice, scope.topic, scope.rating]);

  function change(patch: Partial<Scope>) {
    const next = { ...scope, ...patch };
    const url = '/admin/results?' + scopeQuery(surveyId, next);
    window.history.replaceState({ ...window.history.state, opinionBookmark: null }, '', url);
    setScope(next);
  }
  function refine(patch: Partial<Scope>) {
    setPageSize(12);
    change({ ...patch, topic: '', rating: '', voice: '', fromTop: false });
  }
  function openLayer(next: Scope, openerId: string) {
    const parent = '/admin/results?' + scopeQuery(surveyId, scope);
    window.history.replaceState({
      ...window.history.state, opinionBookmark: { id: openerId, y: window.scrollY },
      opinionTopicLimit: pageSize, opinionVoiceLimit: voiceLimit,
    }, '');
    if (!navigateTo('/admin/results?' + scopeQuery(surveyId, next))) return;
    window.history.replaceState({ opinionParent: parent }, '');
    window.scrollTo({ top: 0, behavior: 'instant' });
  }
  function openVoice(item: OpinionVoice, list = scope, openerId = 'opinion-voice-' + item.id) {
    openLayer({ ...list, voice: item.id, fromTop: atTop }, openerId);
    setResponse(previous => {
      if (previous?.key !== resultKey || !previous.arrivals.has(item.id)) return previous;
      const arrivals = new Set(previous.arrivals);
      arrivals.delete(item.id);
      return { ...previous, arrivals };
    });
  }
  function openGroup(group: Pick<Scope, 'topic' | 'rating'>, choices: OpinionVoice[]) {
    const list = { ...scope, ...group, voice: '', fromTop: false };
    const openerId = group.rating ? 'opinion-rating-' + group.rating : 'opinion-topic-' + group.topic;
    const first = choices[0];
    if (first && choices.every(item => item.id === first.id)) openVoice(first, list, openerId);
    else openLayer(list, openerId);
  }
  function backToList() {
    const viaList = !!scope.voice && !scope.fromTop;
    const parent = viaList ? { ...scope, voice: '' } : { ...scope, topic: '', rating: '' as const, voice: '', fromTop: false };
    const url = '/admin/results?' + scopeQuery(surveyId, parent);
    if (window.history.state?.opinionParent === url) window.history.back();
    else {
      const focus = viaList ? 'opinion-voice-' + scope.voice : scope.rating ? 'opinion-rating-' + scope.rating : 'opinion-topic-' + scope.topic;
      navigateTo(url + '&focus=' + encodeURIComponent(focus));
    }
  }
  function reviewUrl(id: string, source = false, focus = 'opinion-edit', edit = false) {
    const back = scopeQuery(surveyId, scope);
    back.set('focus', focus);
    const params = new URLSearchParams({ survey_id: surveyId, candidate_id: id, return_to: '/admin/results?' + back });
    if (source) params.set('source', '1');
    if (edit) params.set('edit', '1');
    return '/admin/review?' + params;
  }
  function caseUrl(id: string, voiceId: string) {
    const back = scopeQuery(surveyId, scope);
    back.set('focus', 'opinion-voice-' + voiceId);
    return '/admin/insights?' + new URLSearchParams({
      survey_id: surveyId, tab: 'issues', issue_id: id, return_to: '/admin/results?' + back,
    });
  }
  const analysisParams = scopeQuery(surveyId, { ...scope, topic: '', rating: '', voice: '' });
  analysisParams.set('analysis', '1');
  const analysisUrl = '/admin/results?' + analysisParams;

  function startOrganizing(topic: OpinionTopic, voice?: OpinionVoice) {
    setOrganizeNotice('');
    const theme = data?.themes?.find(item => item.id === topic.id && !item.hidden);
    setOrganizing({ topic, themeId: theme?.id, voice });
  }

  function organized(message: string, nextTopic?: string) {
    setOrganizing(null);
    setSourceVoiceId(null);
    setOrganizeNotice(message);
    setRefresh(value => value + 1);
    if (!scope.rating && nextTopic !== undefined && nextTopic !== scope.topic) {
      pendingFocus.current = true;
      change({ topic: nextTopic, voice: nextTopic && scope.fromTop ? scope.voice : '' });
      if (!nextTopic) window.requestAnimationFrame(() => heading.current?.focus());
    }
  }

  function showSource(voice: OpinionVoice) {
    sourceOpener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setSourceVoiceId(voice.id);
  }
  function renderTopic(topic: OpinionTopic) {
    return <button type="button" className="opinion-topic" key={topic.id} id={'opinion-topic-' + topic.id}
      onClick={() => openGroup({ topic: topic.id, rating: '' }, topic.voices)}>
      <TopicMarker topic={topic}/>
      <span className="opinion-topic-title">{displayTitle(topic)}</span>
    </button>;
  }

  if (!surveyId) return <section className="opinion-page"><h1 ref={heading} tabIndex={-1}>意見</h1><div className="opinion-empty">
    <p>調査を選ぶと、届いた意見を読めます。</p>
    {onStart && <button type="button" className="button" onClick={onStart}>収集を始める<ArrowRight size={17} aria-hidden="true"/></button>}
  </div></section>;

  return <section className={atTop ? 'opinion-page' : 'opinion-page opinion-page-detail'} data-source-open={sourceOpen}>
    {atTop && <header className="opinion-heading">
      <h1 ref={heading} tabIndex={-1}>意見</h1>
      <div className="opinion-heading-controls">
        <div className="opinion-periods" role="group" aria-label="対象期間">
          {periodOrder.map(period => <button type="button" key={period}
            aria-label={periods[period]} aria-pressed={scope.period === period} onClick={() => refine({ period })}>{shortPeriods[period]}</button>)}
        </div>
        <StaffToolButton ref={searchOpener} icon={Search} label="検索" tooltipSide="bottom" aria-expanded={searchOpen}
          aria-controls={searchOpen ? searchId : undefined} onClick={() => {
            setSearchOpen(true);
            window.requestAnimationFrame(() => search.current?.focus());
          }}/>
        <div className="opinion-filter-control" ref={filterArea} onBlur={event => {
          if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) setFiltersOpen(false);
        }} onKeyDown={event => {
          if (event.key !== 'Escape' || !filtersOpen) return;
          event.preventDefault();
          setFiltersOpen(false);
          filterOpener.current?.focus();
        }}>
          <StaffToolButton ref={filterOpener} icon={SlidersHorizontal} label="絞り込み" tooltipSide="bottom"
            aria-expanded={filtersOpen} aria-controls={filtersOpen ? filterId : undefined}
            data-active={scope.section !== 'all' || !!scope.origin} onClick={() => setFiltersOpen(open => !open)}/>
          {filtersOpen && <div className="opinion-filter-popover" id={filterId}>
            {data && <div className="opinion-filters" role="group" aria-label="意見の種類">
              {(Object.keys(filters) as TopicSection[]).filter(filter => filter !== 'other' || !!data.overview?.counts.other || topics.some(topic => topic.voices.some(voice => voice.section === 'other')) || scope.section === 'other').map(filter =>
                <button type="button" key={filter} aria-pressed={scope.section === filter} onClick={() => {
                  refine({ section: filter });
                  setFiltersOpen(false);
                  filterOpener.current?.focus();
                }}>{filters[filter]}</button>)}
            </div>}
            {(data?.available_origins?.length || 0) > 1 && <label>データの由来
              <select value={scope.origin || data?.scope.origin || ''} onChange={event => {
                refine({ origin: event.target.value });
                setFiltersOpen(false);
                filterOpener.current?.focus();
              }}>{data?.available_origins?.map(origin => <option key={origin} value={origin}>{originLabel(origin)}</option>)}</select>
            </label>}
            <a className="opinion-text" href={analysisUrl}>集計・整理の詳細<ChevronRight size={16} aria-hidden="true"/></a>
          </div>}
        </div>
      </div>
      {searchOpen && <div id={searchId} className="opinion-search">
        <Search size={18} aria-hidden="true"/><input ref={search} type="search" maxLength={120} value={scope.query}
          aria-label="意見を検索" placeholder="話題・内容・場所を検索" onChange={event => refine({ query: event.target.value })}
          onKeyDown={event => {
            if (event.key !== 'Escape') return;
            event.preventDefault();
            refine({ query: '' }); setSearchOpen(false); searchOpener.current?.focus();
          }}/>
        <StaffToolButton icon={X} label="検索を閉じる" onClick={() => { refine({ query: '' }); setSearchOpen(false); searchOpener.current?.focus(); }}/>
      </div>}
    </header>}
    {(error || retrying) && <p className={retrying ? 'opinion-status' : 'opinion-error'} role={retrying ? 'status' : 'alert'}>
      {retrying ? '意見を再取得中…' : connectionState === 'unavailable' ? 'この調査の意見を表示できません。'
        : data ? '意見の更新に失敗しました。前回取得した意見を表示しています。' : '意見を取得できませんでした。'}
      {!retrying && <button type="button" className="opinion-text" onClick={() => {
        setConnection({ key: resultKey, state: 'retrying' });
        setRefresh(value => value + 1);
      }}>{data ? '再試行' : '再読み込み'}</button>}
    </p>}
    {organizeNotice && <p className="opinion-status" role="status">{organizeNotice}</p>}
    {!data && !error && !retrying && <p className="opinion-loading" role="status"><LoaderCircle size={18} className="spin" aria-hidden="true"/>意見を読み込み中</p>}
    {data && data.state !== 'updating' && atTop && <>
      <div className="opinion-front">
        <section className="opinion-ratings" aria-label="評価から探す">
          {ratingOrder.map(rating => {
            const { label, icon: Icon } = ratings[rating];
            return <button type="button" key={rating} id={'opinion-rating-' + rating} className="opinion-rating"
              onClick={() => openGroup({ rating, topic: '' }, byRating[rating])}>
              <Icon size={23} strokeWidth={1.65} aria-hidden="true"/>
              <span>{label}</span>{' '}<span className="opinion-rating-count">{byRating[rating].length}件</span>
            </button>;
          })}
        </section>
        <section className="opinion-topics" aria-labelledby="opinion-topics-heading">
          <h2 id="opinion-topics-heading">話題</h2>
          <div className="opinion-topic-grid" data-columns={Math.min(3, mainTopics.length)} data-compact={mainTopics.length > 9}>{mainTopics.slice(0, visibleTopicCount).map(renderTopic)}</div>
          {mainTopics.length > visibleTopicCount && <button type="button" className="opinion-text opinion-more" onClick={() => setPageSize(visibleTopicCount + 12)}>さらに表示</button>}
          {!!possibleTopics.length && <details className="opinion-disclosure">
            <summary>関連の候補<ChevronRight size={16} aria-hidden="true"/></summary>
            <div className="opinion-topic-grid" data-columns={Math.min(3, possibleTopics.length)} data-compact={possibleTopics.length > 9}>{possibleTopics.slice(0, visibleTopicCount).map(renderTopic)}</div>
            {possibleTopics.length > visibleTopicCount && <button type="button" className="opinion-text opinion-more" onClick={() => setPageSize(visibleTopicCount + 12)}>さらに表示</button>}
          </details>}
          {!mainTopics.length && !possibleTopics.length && <p className="opinion-status">{scope.query || scope.section !== 'all'
            ? '条件に合う意見はありません。' : '意見はまだ届いていません。'}</p>}
        </section>
      </div>
      {!!criticalReports.length && <details className="opinion-disclosure opinion-attention">
        <summary>安全に関わる申告<ChevronRight size={16} aria-hidden="true"/></summary>
        <ul className="opinion-exceptions">{criticalReports.map(item => <li key={item.candidate_id}><a href={reviewUrl(item.candidate_id, true)}>{item.summary}</a></li>)}</ul>
      </details>}
    </>}
    {data && data.state !== 'updating' && !atTop && <section className="opinion-detail" aria-label={scope.voice ? '個別の意見' : scope.rating ? '評価別の意見' : '話題の詳細'}>
      <button type="button" className="opinion-text opinion-detail-back" aria-label="一覧へ戻る" onClick={backToList}>
        <ArrowLeft size={17} aria-hidden="true"/>{scope.voice && !scope.fromTop && inList ? listTitle : '意見一覧'}
      </button>
      {scope.voice && voice && voiceTopic && <div className="opinion-single" id={'opinion-voice-' + voice.id} tabIndex={-1}>
          <h1 className="opinion-single-text" ref={heading} tabIndex={-1}>{voice.summary || voice.category}</h1>
          {!scope.rating && voiceKind(voice) && <p className="opinion-voice-kind">{voiceKind(voice)}</p>}
          {!!voice.uncertainty?.length && <p className="opinion-detail-meta">{voice.uncertainty.join('、')}</p>}
          <div className="opinion-voice-actions">
            {!!voice.evidence.length && <StaffToolButton icon={MessageSquareQuote} label="来訪者の発言"
              aria-expanded={sourceOpen} aria-controls={sourceOpen ? 'selected-opinion-source' : undefined}
              onClick={() => sourceOpen ? setSourceVoiceId(null) : showSource(voice)}/>}
            {canEdit ? <OpinionActions editId={'opinion-edit-' + voice.id} editUrl={reviewUrl(voice.id, false, 'opinion-voice-' + voice.id, true)}
              recordUrl={reviewUrl(voice.id, false, 'opinion-voice-' + voice.id)}
              onAddCase={voice.section !== 'inquiry' && voice.evidence.length ? () => setCaseVoice(voice) : undefined}
              onMove={voice.conversation_id ? () => startOrganizing(voiceTopic, voice) : undefined}
              onEditTopic={scope.fromTop && active && activeTheme ? () => startOrganizing(active) : undefined}/>
              : <StaffToolLink label="意見の記録" icon={History} href={reviewUrl(voice.id, false, 'opinion-voice-' + voice.id)}/>}
          </div>
          {savedCase?.voiceId === voice.id && <p className="opinion-case-saved" role="status">対応を登録しました。
            <a href={caseUrl(savedCase.id, voice.id)}>登録した対応を見る<ArrowRight size={16} aria-hidden="true"/></a>
          </p>}
        </div>}
      {scope.voice && !voice && <h1 ref={heading} tabIndex={-1} className="opinion-single-text">この意見は現在の条件で表示できません。</h1>}
      {!scope.voice && <>
        <header className="opinion-detail-intro">
          <div><h1 ref={heading} tabIndex={-1}>{listTitle}</h1>
            {active?.tentative && <p className="opinion-detail-meta">関連の候補</p>}
          </div>
          {canEdit && active && activeTheme && <StaffToolButton icon={Pencil} label="話題を編集" onClick={() => startOrganizing(active)}/>}
        </header>
        {listVoices.length ? <ul className="opinion-voice-list">
          {listVoices.slice(0, visibleVoiceCount).map(item => <li key={item.id}>
            <button type="button" id={'opinion-voice-' + item.id} onClick={() => openVoice(item)}>
              <span>{item.summary || item.category}</span><ChevronRight size={17} aria-hidden="true"/>
            </button>
          </li>)}
        </ul> : <p className="opinion-status">条件に合う意見はありません。</p>}
        {listVoices.length > visibleVoiceCount && <button type="button" className="opinion-text opinion-more"
          onClick={() => setVoiceLimit(visibleVoiceCount + 12)}>続きの意見を表示</button>}
      </>}
    </section>}
    {data && (!scope.voice || updating) && <div className="opinion-live" role="status">
      {newVoiceCount > 0 && <p className="opinion-status">新着の意見が{newVoiceCount}件届きました。</p>}
      {updating && <p className="opinion-status">一覧を更新中です。</p>}
      {!!data.counts.processing_pending && !updating && <p className="opinion-status">{data.counts.processing_pending}会話を整理中。</p>}
      {!!data.counts.processing_failed && !updating && <p className="opinion-status">
        <span>{data.counts.processing_failed}会話の整理に失敗しました。発言は保存されています。</span> <a href={analysisUrl}>状況を見る</a>
      </p>}
    </div>}
    {voice && sourceOpen && <OpinionSourcePanel voice={voice} opener={sourceOpener}
      surveyId={surveyId} onClose={() => setSourceVoiceId(null)}/>}
    {canEdit && organizing && data && <OpinionOrganize key={organizing.voice?.id || organizing.topic.id}
      surveyId={surveyId} origin={data.scope.origin} schemaId={data.scope.schema_id} display={customDisplay}
      {...organizing} onClose={() => setOrganizing(null)} onSaved={organized}/>}
    {canEdit && caseVoice && <OpinionCaseDialog voice={caseVoice} onClose={() => setCaseVoice(null)}
      onSaved={id => { setCaseVoice(null); setSavedCase({ id, voiceId: caseVoice.id }); }}/>}
  </section>;
}
