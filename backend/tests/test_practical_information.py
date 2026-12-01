"""Product workflows use fictional fixtures; never a live model or device."""
from copy import deepcopy
import csv
import io

from fastapi.testclient import TestClient
import pytest

from backend.app.fixtures import FIXTURES, DEMO_SCHEMA
from backend.app.information import information_type
from backend.app.main import create_app
from backend.app.observations import classify_observation, eligible
from backend.app.providers import LLMProvider, ProviderError
from backend.app.model_policy import reservation_estimate


def project(client):
    response = client.post('/api/projects/start', json={'title': '架空・山の施設', 'purpose': '体験と案内の質問を分ける'})
    assert response.status_code == 201
    return response.json()


def test_questions_keep_their_type_and_source_without_becoming_improvement_work(tmp_path):
    with TestClient(create_app(db_path=tmp_path/'flow.sqlite3', ai_mode='demo')) as client:
        survey = project(client)
        assert client.post('/api/knowledge/demo', params={'facility_id':survey['id']}).status_code == 201
        conversation = client.post('/api/conversations', json={'survey_id':survey['id']}).json()
        fixture = next(f for f in FIXTURES if f['id']=='orientation_inquiry')
        assert client.post(f"/api/conversations/{conversation['id']}/messages", json={'text':fixture['messages'][0]}).status_code == 200
        result = client.post(f"/api/conversations/{conversation['id']}/finish").json()
        assert len(result['candidates']) == 2
        question = next(c for c in result['candidates'] if c['kind']=='inquiry')
        assert question['information_type']=='inquiry' and question['ai_proposal']['kind']=='inquiry'
        assert question['location'] is None and not question['needs_confirmation']
        summary = client.get('/api/results',params={'survey_id':survey['id']}).json()
        assert summary['counts']['voices']==1 and summary['inquiry_counts']=={'opinions':1,'conversations':1,'topics':1}
        assert all(question['id'] not in topic['candidate_ids'] for topic in summary['concern_topics'])
        assert summary['inquiry_topics'][0]['observations'][0]['information_type']=='inquiry'
        csv_result=client.get('/api/export.csv',params={'survey_id':survey['id']})
        rows=list(csv.DictReader(io.StringIO(csv_result.content.decode('utf-8-sig'))))
        assert next(row for row in rows if row['id']==question['id'])['information_type']=='inquiry'
        # A deliberate correction has history and leaves the initial proposal.
        changed=client.patch('/api/candidates/'+question['id'],json={'expected_revision':question['revision'],'status':'pending','kind':'context'}).json()
        assert changed['kind']=='context' and changed['ai_proposal']==question['ai_proposal']
        assert changed['history'] and changed['revision']==question['revision']+1


def test_greeting_only_session_does_not_invent_voices(tmp_path):
    with TestClient(create_app(db_path=tmp_path/'greeting.sqlite3',ai_mode='demo')) as client:
        survey=project(client)
        conversation=client.post('/api/conversations',json={'survey_id':survey['id']}).json()
        text=next(f for f in FIXTURES if f['id']=='short_thanks')['messages'][0]
        client.post(f"/api/conversations/{conversation['id']}/messages",json={'text':text})
        result=client.post(f"/api/conversations/{conversation['id']}/finish").json()
        assert result['candidates']==[] and any(m['text']==text for m in result['messages'])
        summary=client.get('/api/results',params={'survey_id':survey['id']}).json()
        assert summary['counts']['voices']==summary['counts']['inquiries']==0


def test_social_label_cannot_hide_a_regional_report():
    base={'item_id':'opinion','category':'その他','value':'こんにちは','summary':'挨拶','kind':'social','sentiment':'neutral',
          'evidence':[{'message_id':'m','quote':'こんにちは'}]}
    result=classify_observation(base,DEMO_SCHEMA,[{'id':'m','role':'user','text':'こんにちは。展望台にゴミがありました。'}])
    assert result['aggregation_status']=='excluded' and result['human_review']=='unreviewed'
    assert not eligible({**base,**result})
    mixed=deepcopy(base);mixed['evidence'][0]['quote']='こんにちは。展望台にゴミがありました。'
    result=classify_observation(mixed,DEMO_SCHEMA,[{'id':'m','role':'user','text':mixed['evidence'][0]['quote']}])
    assert result['aggregation_status']=='included' and information_type(mixed)=='context'


def test_role_diagnostics_handles_bad_unused_setting_without_sending(tmp_path,monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY','fictional-secret-do-not-show')
    monkeypatch.setenv('LLM_SUMMARY_REASONING_EFFORT','none')
    provider=LLMProvider()
    with TestClient(create_app(db_path=tmp_path/'diagnostic.sqlite3',ai_mode='llm',provider=provider,generation_enabled=False)) as client:
        response=client.get('/api/llm/diagnostics')
        assert response.status_code==200 and 'fictional-secret-do-not-show' not in response.text
        roles={r['task']:r for r in response.json()['roles']}
        assert roles['dialogue']['valid'] and not roles['summary']['valid']
        assert client.get('/api/health').status_code==200
        assert 'configuration_error' in provider.metadata()['roles']['summary']
        with pytest.raises(ProviderError):provider.build_request('summary',{})


def test_known_models_share_strict_standard_cost_policy_and_unknown_stops():
    body={'model':'gpt-6.1-sol','service_tier':'default','max_completion_tokens':1000,'messages':[]}
    endpoint='https://api.openai.com/v1/chat/completions'
    first=reservation_estimate(body,endpoint)[2]
    lighter=reservation_estimate({**body,'model':'gpt-6-luna'},endpoint)[2]
    assert lighter < first
    for changed in ({'model':'unknown'},{'service_tier':'fast'},{'max_completion_tokens':-1}):
        with pytest.raises(ValueError):reservation_estimate({**body,**changed},endpoint)


def test_same_inquiry_subject_does_not_duplicate_by_old_source_category(tmp_path):
    from backend.app.store import Store
    from backend.app.results import ResultsService
    from backend.tests.test_result_inquiries import saved_candidate
    store=Store(tmp_path/'inquiries.sqlite3')
    first=saved_candidate('old','休憩できる場所は、ほかにありますか？')
    first['category']='その他'
    second=saved_candidate('new','ほかに休める場所はありますか？',kind='inquiry')
    with store.transaction() as conn:
        store.put(conn,'survey',{'id':'survey','title':'架空施設','theme_profile':'legacy_park'})
        store.put(conn,'schema',{'id':'schema','survey_id':'survey','version':1})
        store.put(conn,'conversation',{'id':'conversation','survey_id':'survey','schema_id':'schema','origin':'llm','status':'completed',
            'messages':[{'id':'m1','role':'user','text':first['summary']+second['summary']}]})
        for value in [first,second]:store.put(conn,'candidate',value)
    report=ResultsService(store).summary('survey')
    assert report['inquiry_counts']=={'opinions':2,'conversations':1,'topics':1}
    assert set(report['inquiry_topics'][0]['source_categories'])=={'その他','案内'}
    assert report['counts']['voices']==0 and not report['concern_topics']
    with store.connection() as conn:
        assert store.get(conn,'candidate','old')==first
