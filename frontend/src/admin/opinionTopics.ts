import type { ResultTopic, TopicSection, VoiceResults, VoiceSection } from './ResultsPage';
import type { ThemeObservation } from './SemanticThemes';
import { browseSection } from './opinionBrowse';
import type { SchemaDisplay, TopicIcon } from './topicDisplay';

export interface OpinionVoice extends ThemeObservation {
  section: VoiceSection;
  uncertainty?: string[];
}

export interface OpinionTopic {
  id: string;
  title: string;
  category: string;
  voices: OpinionVoice[];
  aliases: string[];
  tentative?: boolean;
  manualTitle?: boolean;
  titleSource?: 'category' | 'source' | 'theme' | 'subject';
  icon?: TopicIcon;
}

export function inquiryText(voice: ThemeObservation) {
  // A provider can reuse a mixed turn's summary for both its concern and
  // question. Prefer a whole, validated question quote; avoid guessing
  // which sentence in a broader quote is the question.
  const question = voice.evidence.find(item => /^[^。！？!?\r\n]+[？?]$/.test(item.quote.trim()));
  if (question) return question.quote.trim();
  if (voice.information_type === 'inquiry' && voice.evidence.length) {
    return voice.evidence.map(item => item.quote).join(' ');
  }
  return /^[^。！？!?\r\n]+[？?]$/.test(voice.summary.trim()) ? voice.summary : '';
}

function voicesFor(topic: ResultTopic, inquiry: boolean): OpinionVoice[] {
  const observations = topic.observations?.length ? topic.observations : voicesFromQuotes(topic);
  return observations.map(observation => {
    const voice = { category: topic.category, location: topic.location, sentiment: topic.sentiment, ...observation };
    const section = browseSection(voice, inquiry ? 'inquiry' : topic.section);
    return { ...voice, summary: section === 'inquiry' ? inquiryText({ ...voice, information_type: 'inquiry' }) : voice.summary, section };
  });
}

function voicesFromQuotes(topic: ResultTopic): ThemeObservation[] {
  const voices = new Map<string, ThemeObservation>();
  for (const source of topic.representative_quotes) {
    const existing = voices.get(source.candidate_id);
    if (existing) existing.evidence.push(source);
    else voices.set(source.candidate_id, {
      id: source.candidate_id, conversation_id: source.conversation_id, summary: source.quote, evidence: [source],
    });
  }
  return [...voices.values()];
}

function inquiryTitle(topic: ResultTopic): Pick<OpinionTopic, 'title' | 'titleSource'> {
  const subject = topic.label.trim();
  const isSourceText = topic.representative_quotes.some(source => source.quote.trim().startsWith(subject));
  if (subject.length && subject.length <= 24 && !/[。！？!?]/.test(subject) && !isSourceText) {
    return { title: subject, titleSource: 'source' };
  }
  const categories = topic.source_categories ?? [];
  if (categories.length === 1 && categories[0] && categories[0] !== 'その他') {
    return { title: categories[0], titleSource: 'category' };
  }
  return { title: '施設案内', titleSource: 'source' };
}

function independentTitle(topic: ResultTopic) {
  const title = topic.category || topic.label.split(' × ')[0];
  return title && title !== 'その他' ? title : '個別の声';
}

const shortPassage = (text: string) => text.length > 1 && text.length <= 24 && !/[、。！？!?\r\n]/.test(text);
const isTemporalPlace = (text: string) => /た(?:ところ|あと|後)$/.test(text);
const voiceTypeLabel: Record<VoiceSection, string> = {
  positive: '好評', concern: '困りごと・要望', inquiry: '質問', other: '個別の声',
};

function groundedTitle(voice: OpinionVoice, category: string, individual: boolean) {
  const location = voice.location?.trim();
  if (!location || isTemporalPlace(location) || (!individual && (!category || !location.includes(category) || location === category))) return undefined;
  const quotes = voice.evidence;
  const isQuoted = (text: string) => shortPassage(text) && quotes.some(item => item.quote.includes(text));
  if (individual) {
    // A short attribute citation can qualify the location if it is contained
    // in the already validated citation of this specific observation.
    const context = voice.attributes?.flatMap(attribute => attribute.evidence || []).find(evidence =>
      evidence.quote.includes(location) && shortPassage(evidence.quote)
      && quotes.some(item => item.message_id === evidence.message_id && item.quote.includes(evidence.quote)));
    if (context) return context.quote;
  }
  if (isQuoted(location)) return location;
  if (!individual) {
    // Composed places may differ from the literal wording. Use only the
    // longest contiguous suffix that still names the category in the quote.
    const pieces = location.split('の');
    for (let index = 1; index < pieces.length; index++) {
      const suffix = pieces.slice(index).join('の');
      if (suffix !== category && suffix.includes(category) && isQuoted(suffix)) return suffix;
    }
  }
  return undefined;
}

function individualTitle(voice: OpinionVoice) {
  const location = groundedTitle(voice, '', true);
  const type = voiceTypeLabel[voice.section];
  return location ? location + (voice.section === 'other' ? '' : '（' + type + '）') : type;
}

export function opinionTopics(data: VoiceResults): OpinionTopic[] {
  const inquiries = new Set((data.inquiry_topics || []).map(topic => topic.id));
  const topics = [...new Map([...data.topics, ...(data.inquiry_topics || [])].map(topic => [topic.id, topic])).values()];
  const voices = new Map(topics.flatMap(topic => voicesFor(topic, inquiries.has(topic.id))).map(voice => [voice.id, voice]));
  const used = new Set<string>();
  const projected: OpinionTopic[] = [];
  const themes = [...(data.themes || [])].sort((a, b) => Number(!!b.manual_adjustment) - Number(!!a.manual_adjustment));
  const manuallySeparated = new Set(themes.flatMap(theme => theme.excluded_ids || []));
  for (const theme of themes) {
    if (theme.hidden || theme.topic_type === 'inquiry') continue;
    const tentative = theme.relatedness === 'possible';
    const members = [...new Set(theme.member_ids)].flatMap(id => {
      const voice = voices.get(id);
      return voice && voice.section !== 'inquiry' && (tentative || theme.manual_adjustment || !used.has(id)) ? [voice] : [];
    });
    if (!members.length) continue;
    if (!tentative) members.forEach(voice => used.add(voice.id));
    const commonCategory = new Set(members.map(voice => voice.category)).size === 1 ? members[0].category : null;
    const subjects = members.map(voice => voice.display_subject);
    const subject = subjects[0];
    const canonicalLabel = !theme.manual_adjustment && theme.method === 'controlled_semantic_rules'
      && subject && subjects.every(item => item?.key === subject.key) ? subject.label : theme.label;
    projected.push({
      id: theme.id,
      title: canonicalLabel,
      category: commonCategory || theme.label,
      voices: members,
      aliases: [...(theme.aliases ?? []), ...topics.filter(topic => topic.candidate_ids.some(id => members.some(voice => voice.id === id))).map(topic => topic.id)],
      tentative,
      manualTitle: theme.manual_adjustment,
      titleSource: !theme.manual_adjustment && theme.method === 'controlled_semantic_rules'
        && canonicalLabel === commonCategory ? 'category' : 'theme',
    });
  }
  // These are display groups only. Raw observations, links, and revisions keep
  // their own identities; recognized subjects can span places and evaluations.
  const subjects = new Map<string, OpinionTopic>();
  for (const topic of topics) {
    const inquiry = inquiries.has(topic.id);
    const available = voicesFor(topic, inquiry).filter(voice => !used.has(voice.id));
    if (!available.length) continue;
    const remaining: OpinionVoice[] = [];
    for (const voice of available) {
      const subject = !inquiry && voice.display_subject;
      if (subject && voice.schema_id && !manuallySeparated.has(voice.id)) {
        const id = 'subject:' + voice.schema_id + ':' + subject.key;
        const group = subjects.get(id);
        if (group) {
          group.voices.push(voice);
          if (!group.aliases.includes(topic.id)) group.aliases.push(topic.id);
        } else {
          subjects.set(id, { id, title: subject.label, category: subject.label, voices: [voice], aliases: [topic.id], titleSource: 'subject' });
        }
      } else if (!inquiry && (manuallySeparated.has(voice.id) || independentTitle(topic) === '個別の声')) {
        projected.push({ id: 'voice:' + voice.id, title: individualTitle(voice), category: topic.category, voices: [voice], aliases: [topic.id], titleSource: 'source' });
      } else {
        remaining.push(voice);
      }
    }
    if (remaining.length) {
      const sourceTitle = !inquiry && remaining.length === 1 ? groundedTitle(remaining[0], topic.category, false) : undefined;
      const label: Pick<OpinionTopic, 'title' | 'titleSource'> = inquiry ? inquiryTitle(topic) : {
        title: sourceTitle || independentTitle(topic),
        titleSource: sourceTitle ? 'source' : 'category',
      };
      projected.push({ id: topic.id, ...label, category: topic.category, voices: remaining, aliases: [] });
    }
  }
  projected.push(...subjects.values());
  projected.sort((a, b) => Number(!!a.tentative) - Number(!!b.tentative) || b.voices.length - a.voices.length);
  return projected;
}

const normalize = (value: string) => value.normalize('NFKC').toLocaleLowerCase('ja');
const labelKey = (value: string) => normalize(value).trim().replace(/\s+/g, ' ');
const wordSegmenter = typeof Intl.Segmenter === 'function' ? new Intl.Segmenter('ja', { granularity: 'word' }) : undefined;
const evidenceSentence = /^[^、，。！？!?\r\n]+[。！？!?]?$/;
const nominalWord = /^[\p{Script=Han}\p{Script=Katakana}ー\p{Nd}A-Za-z]+$/u;

function groupedByLabel(topics: OpinionTopic[], label: (topic: OpinionTopic) => string) {
  const groups = new Map<string, OpinionTopic[]>();
  for (const topic of topics) {
    const key = labelKey(label(topic));
    const group = groups.get(key);
    if (group) group.push(topic);
    else groups.set(key, [topic]);
  }
  return groups.values();
}

function distinctiveExcerpt(topic: OpinionTopic, peers: OpinionTopic[]) {
  const voice = topic.voices.find(item => item.evidence.length);
  if (!voice) return undefined;
  const peerDescriptions = peers.flatMap(peer => peer.voices).map(item => labelKey([
    item.summary, item.location, ...(item.attributes ?? []).map(attribute => attribute.raw_text),
  ].filter(Boolean).join(' ')));
  const relatedTerms = [labelKey(topic.title), ...peerDescriptions];
  const groundedForAll = (phrase: string) => topic.voices.every(item =>
    item.evidence.some(reference => reference.quote.includes(phrase))
    && (topic.voices.length === 1 || labelKey(item.summary).includes(labelKey(phrase))));
  const summary = labelKey(voice.summary);

  // Use a quoted nominal heading or a whole short statement. Japanese word
  // segmentation alone can split predicates such as 落ち着く into fragments.
  if (wordSegmenter) {
    for (const { quote } of voice.evidence) {
      for (const clause of quote.split(/[、，。！？!?\r\n]/)) {
        let noun = '';
        for (const part of wordSegmenter.segment(clause.trim())) {
          if (!part.isWordLike || !nominalWord.test(part.segment)) break;
          noun += part.segment;
        }
        const key = labelKey(noun);
        if (noun.length >= 3 && noun.length <= 18 && summary.startsWith(key)
          && !relatedTerms.some(text => text.includes(key)) && groundedForAll(noun)) return noun;
      }
    }
  }

  // A short, standalone quote can serve as-is when the summary is generic.
  // With multiple citations, a short quote might be context for a different
  // turn. Keep the category and type unless a verified heading was found.
  if (voice.evidence.length !== 1) return undefined;
  const quote = voice.evidence[0].quote.trim();
  const phrase = quote.replace(/[。！？!?]$/, '');
  const key = labelKey(phrase);
  if (evidenceSentence.test(quote) && phrase.length >= 4 && phrase.length <= 18
    && !labelKey(topic.title).includes(key) && groundedForAll(phrase)
    && peers.every(peer => peer.voices.every(item => item.evidence.every(reference => !labelKey(reference.quote).includes(key))))) {
    return phrase;
  }
}

function topicKindLabel(topic: OpinionTopic) {
  const types = new Set(topic.voices.map(voice => {
    if (voice.section === 'inquiry') return '質問';
    if (voice.kind === 'request' || voice.kind === 'improvement_request') return '要望';
    if (voice.kind === 'correction') return '言い直し';
    if (voice.section === 'concern') return '困りごと';
    if (voice.section === 'positive') return '好評';
    return '';
  }));
  return types.size === 1 ? types.values().next().value : undefined;
}

export function topicDisplayTitles(topics: OpinionTopic[]) {
  const titles = new Map(topics.map(topic => [topic.id, topic.title]));
  const qualify = (topic: OpinionTopic, detail: string) => `${topic.title}（${detail}）`;
  for (const group of groupedByLabel(topics, topic => topic.title)) {
    if (group.length < 2) continue;
    const locations = group.map(topic => {
      const [voice] = topic.voices;
      const location = voice?.location?.trim();
      if (topic.voices.length !== 1 || voice.section === 'inquiry' || !location || !shortPassage(location) || isTemporalPlace(location)) return '';
      return voice.evidence.some(item => item.quote.includes(location)) ? location : '';
    });
    const manualCount = group.filter(topic => topic.manualTitle).length;
    for (const [index, topic] of group.entries()) {
      if (topic.manualTitle && manualCount === 1) continue;
      const place = locations[index];
      const uniquePlace = place && !topic.title.includes(place)
        && locations.every((other, n) => n === index || labelKey(other) !== labelKey(place));
      const peers = group.filter(peer => peer !== topic);
      const kind = topicKindLabel(topic);
      const detail = (uniquePlace ? place : kind === '質問' ? undefined : distinctiveExcerpt(topic, peers)) || kind;
      if (detail && !topic.title.includes(detail)) titles.set(topic.id, qualify(topic, detail));
    }
  }
  const allocated = new Set([...titles.values()].map(labelKey));
  for (const group of groupedByLabel(topics, topic => titles.get(topic.id)!)) {
    if (group.length < 2) continue;
    const manualCount = group.filter(topic => topic.manualTitle).length;
    let index = 1;
    for (const topic of [...group].sort((a, b) => a.id.localeCompare(b.id))) {
      if (topic.manualTitle && manualCount === 1) continue;
      const title = titles.get(topic.id)!;
      let candidate = `${title}（${index++}）`;
      while (allocated.has(labelKey(candidate))) candidate = `${title}（${index++}）`;
      allocated.add(labelKey(candidate));
      titles.set(topic.id, candidate);
    }
  }
  return titles;
}

export function searchTopics(topics: OpinionTopic[], section: TopicSection, query: string, titles?: ReadonlyMap<string, string>): OpinionTopic[] {
  const terms = normalize(query).split(/\s+/).filter(Boolean);
  return topics.flatMap(topic => {
    const voices = topic.voices.filter(voice => section === 'all' || voice.section === section);
    const topicText = normalize([topic.title, titles?.get(topic.id), topic.category].filter(Boolean).join(' '));
    const matching = terms.length ? voices.filter(voice => {
      const text = normalize([topicText, voice.summary, voice.category, voice.location].filter(Boolean).join(' '));
      return terms.every(term => text.includes(term));
    }) : voices;
    return matching.length ? [{ ...topic, voices: matching }] : [];
  });
}

export function applyTopicDisplay(topics: OpinionTopic[], schemas: SchemaDisplay[]) {
  const preferences = new Map(schemas.map(schema => [
    schema.schema_id, new Map(schema.categories.map(category => [category.category, category])),
  ]));
  return topics.map(topic => {
    const first = topic.voices[0];
    if (!first?.schema_id || !first.category
      || !topic.voices.every(voice => voice.schema_id === first.schema_id && voice.category === first.category)) return topic;
    const preference = preferences.get(first.schema_id)?.get(first.category);
    if (!preference) return topic;
    const categoryEntrance = topic.titleSource === 'category' || (topic.titleSource === 'subject' && topic.title === first.category);
    return { ...topic, title: categoryEntrance && preference.display_name ? preference.display_name : topic.title, icon: preference.icon };
  });
}

export function topicConversationCount(topic: OpinionTopic) {
  return new Set(topic.voices.flatMap(voice => voice.conversation_id ? [voice.conversation_id] : [])).size;
}

export function representativeVoice(topic: OpinionTopic) {
  return topic.voices.find(voice => voice.evidence.length && voice.summary.trim());
}
