import unittest
from unittest.mock import patch
from pipeline import article_source, analyze, quality, render, emailer, settings

ROOT = article_source.BUCKET
PREFIX = ROOT + 'PMC42.1/'
MEDIA = 's3://pmc-oa-opendata/PMC42.1/'
XML = b'''<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta>
<permissions><copyright-statement>Author et al.</copyright-statement>
<license><license-p><ext-link xlink:href="https://creativecommons.org/licenses/by/4.0/">CC BY</ext-link></license-p></license>
</permissions></article-meta></front><body><sec><title>Results</title><p>Outcome was 95.5% at 3 years.</p>
<fig id="f1"><label>Figure 1</label><caption><p>Reproduced with permission.</p></caption><graphic xlink:href="other.jpg"/></fig>
<fig id="f2"><label>Figure 2</label><caption><p>Primary endpoint.</p></caption><graphic xlink:href="own.jpg"/></fig>
</sec></body></article>'''
META = {'pmcid': 'PMC42', 'pmid': 123, 'doi': '10.1234/example', 'citation': 'Author et al. 2026', 'is_pmc_openaccess': True,
        'license_code': 'CC BY', 'media_urls': [MEDIA+'other.jpg', MEDIA+'own.jpg?md5=123']}

class SourceTests(unittest.TestCase):
    def test_licensed_same_article_figure_with_results(self):
        with patch.object(article_source, '_get', return_value=XML), patch.object(article_source, '_versions', return_value=['PMC42.1']), patch.object(article_source, '_metadata', return_value=META):
            record = article_source.lookup({'pmcid':'PMC42','pmid':'123','doi':'10.1234/example'})
        self.assertIn('95.5%', record['evidence'])
        self.assertEqual(record['figure']['url'], PREFIX+'own.jpg')
        self.assertEqual(record['figure']['label'], 'Figure 2')
        self.assertEqual(record['figure']['credit'], 'Author et al. 2026')
        payload = render.paper_payload({'figure': record['figure'], 'evidence': record['evidence']})
        self.assertNotIn('evidence', payload)
        self.assertIn('own.jpg', emailer._must_read_block(payload, {}, {}))

    def test_mismatch_or_restricted_license_is_not_ingested(self):
        with patch.object(article_source, '_versions', return_value=['PMC42.1']), patch.object(article_source, '_metadata', return_value=META), patch.object(article_source, '_get') as get:
            self.assertEqual(article_source.lookup({'pmcid':'PMC42','doi':'10.1234/wrong'}), {})
            get.assert_not_called()
        with patch.object(article_source, '_versions', return_value=['PMC42.1']), patch.object(article_source, '_metadata', return_value={**META,'license_code':'CC BY-NC'}):
            self.assertEqual(article_source.lookup({'pmcid':'PMC42','pmid':'123'}), {})

    def test_full_text_evidence_for_both_model_steps(self):
        p = {'abstract':'Original abstract', 'evidence':'Results: outcome 95.5%'}
        self.assertIn('95.5%', analyze.source_text(p))
        self.assertIn('95.5%', quality.judge_prompt(p,{})[-1]['content'])

    def test_agnes_quality_profile(self):
        with patch.dict('os.environ', {'AGNES_API_KEY':'agn-fake','OPENCODE_API_KEY':'other-fake'}, clear=True):
            profile = settings.load_profile()
            for client in (quality.make_judge(profile), quality.make_repair(profile)):
                self.assertEqual(client.api_key, 'agn-fake')
                self.assertEqual(client.base_url, 'https://apihub.agnes-ai.com/v1')

if __name__ == '__main__':
    unittest.main()
