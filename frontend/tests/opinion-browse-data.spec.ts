import { expect, test } from '@playwright/test';
import { browseSection, ratingVoices } from '../src/admin/opinionBrowse';
import { opinionTopics, searchTopics } from '../src/admin/opinionTopics';
import type { ResultTopic, VoiceResults, VoiceSection } from '../src/admin/ResultsPage';
import type { SemanticTheme, ThemeObservation } from '../src/admin/SemanticThemes';

function topic(id: string, text: string, kind: string, sentiment: string, section: VoiceSection): ResultTopic {
  const evidence = { candidate_id: id, message_id: 'm-' + id, conversation_id: 'same-visit', quote: text, revision: 1 };
  return {
    id: 't-' + id, label: '展示体験', category: '展示体験', location: null, sentiment, section,
    conversations: 1, opinions: 1, candidate_ids: [id], representative_quotes: [evidence],
    observations: [{ id, kind, sentiment, summary: text, conversation_id: evidence.conversation_id, evidence: [evidence] }],
  };
}

function group(id: string, members: string[], possible = false): SemanticTheme {
  return { id, label: id, method: 'manual', reason: '', member_ids: members,
    relatedness: possible ? 'possible' : 'related', revision: 1, observations: [], conversations: 1 };
}

function results(topics: ResultTopic[], themes: SemanticTheme[] = []): VoiceResults {
  return {
    survey_id: 'museum', topics, inquiry_topics: topics.filter(t => t.section === 'inquiry'), themes, exceptions: [],
    scope: { date_from: null, date_to: null, origin: 'demo', schema_id: 'published' },
    counts: { conversations: 1, opinions: topics.length, included: topics.length, held: 0, excluded: 0,
      unreviewed: topics.length, processing_pending: 0, processing_failed: 0 },
    version: 1, fingerprint: 'fixture', generated_at: '', state: 'current', headline: '',
  };
}

test('同じ会話の好評と要望を個別に数え、複数話題の所属・検索一致・複数引用で水増ししない', () => {
  const praise = topic('up', '星座模型を動かせて楽しかった', 'appreciation', 'positive', 'positive');
  const request = topic('down', '星座模型の文字を大きくしてほしい', 'request', 'neutral', 'concern');
  const topics = opinionTopics(results([praise, request], [
    group('展示体験', ['up', 'down', 'up']), group('投影の候補', ['up', 'down'], true),
  ]));
  const matched = searchTopics(topics, 'all', '星座模型');
  expect(matched.map(t => t.voices.map(v => v.id))).toEqual([['up', 'down'], ['up', 'down']]);
  const ratings = ratingVoices(matched);
  expect(ratings.positive.map(v => v.id)).toEqual(['up']);
  expect(ratings.concern.map(v => v.id)).toEqual(['down']);
  expect(ratings.positive[0]).toBe(matched[0].voices[0]);
  expect(ratingVoices(searchTopics(topics, 'all', '文字')).positive).toEqual([]);
  expect(ratingVoices(searchTopics(topics, 'concern', '投影')).concern).toEqual(ratings.concern);

  const legacy: ResultTopic = { ...praise, observations: undefined, representative_quotes: [
    ...praise.representative_quotes, { ...praise.representative_quotes[0], message_id: '補足', quote: 'また動かしたい' },
  ] };
  const projected = opinionTopics(results([legacy]));
  expect(projected[0].voices).toHaveLength(1);
  expect(ratingVoices(projected).positive[0].evidence.map(e => e.quote)).toEqual(['星座模型を動かせて楽しかった', 'また動かしたい']);
  expect(ratingVoices(opinionTopics(results([{ ...request, observations: undefined }]))).concern).toHaveLength(1);
});

test('質問・中立・評価を絞れない発言は話題と詳細絞り込みで読める', () => {
  const topics = opinionTopics(results([
    topic('q', '模型はどこですか？', 'request', 'neutral', 'inquiry'),
    topic('fact', '模型を見てから帰りました', 'context', 'neutral', 'other'),
    topic('mixed', '模型には好きなところも苦手なところもある', 'context', 'mixed', 'concern'),
    topic('conflict', '模型にはいろいろな面があった', 'problem', 'positive', 'concern'),
  ]));
  expect(ratingVoices(topics)).toEqual({ positive: [], concern: [] });
  expect(searchTopics(topics, 'inquiry', 'どこ').flatMap(t => t.voices).map(v => v.id)).toEqual(['q']);
  expect(searchTopics(topics, 'other', '模型').flatMap(t => t.voices).map(v => v.id).sort()).toEqual(['conflict', 'fact', 'mixed']);
  const oldQuestion: ThemeObservation = { id: 'q', summary: 'どこですか？', kind: 'request',
    sentiment: 'neutral', information_type: 'inquiry', evidence: [] };
  expect(browseSection(oldQuestion)).toBe('inquiry');
  expect(browseSection({ ...oldQuestion, information_type: 'improvement_request', kind: 'request' })).toBe('concern');
  const question = topic('source-only', '模型はどちらにありますか', 'inquiry', 'neutral', 'inquiry');
  const oldTopic = opinionTopics(results([{ ...question, observations: undefined }]));
  expect(searchTopics(oldTopic, 'inquiry', 'どちら')[0].voices[0].summary).toBe('模型はどちらにありますか');
});

test('訂正後の同じIDを新しい評価へ移し、対象外の意見や前の取得結果を持ち越さない', () => {
  const quote = '楽しく見るために、展示の説明を増やしてほしい。';
  const before = topic('stable-id', quote, 'appreciation', 'positive', 'positive');
  before.observations![0].summary = '展示を楽しめた';
  const after = topic('stable-id', quote, 'request', 'neutral', 'concern');
  after.observations![0].summary = '展示の説明を増やしてほしい';
  const first = ratingVoices(opinionTopics(results([before])));
  const second = ratingVoices(opinionTopics(results([after])));
  expect(first.positive[0].id).toBe(second.concern[0].id);
  expect(second.positive).toHaveLength(0);
  expect(first.positive[0].evidence[0].quote).toBe(quote);
  expect(second.concern[0].evidence[0].quote).toBe(quote);
  expect(second.concern[0].summary).toBe('展示の説明を増やしてほしい');
  expect(ratingVoices(opinionTopics(results([])))).toEqual({ positive: [], concern: [] });
});

test('多数の意見でも件数と表示対象が一意に対応する', () => {
  const raw = Array.from({ length: 160 }, (_, index) => index % 2
    ? topic('v' + index, '音量を調整したい', 'request', 'neutral', 'concern')
    : topic('v' + index, '音量がちょうど良かった', 'appreciation', 'positive', 'positive'));
  const ids = raw.flatMap(t => t.candidate_ids);
  const topics = opinionTopics(results(raw, [group('展示', ids), group('音響の候補', ids, true)]));
  const all = ratingVoices(searchTopics(topics, 'all', '音量'));
  expect(all.positive).toHaveLength(80);
  expect(all.concern).toHaveLength(80);
  expect(new Set([...all.positive, ...all.concern].map(v => v.id)).size).toBe(160);
});
