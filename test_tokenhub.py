"""Local safeguards for the TokenHub compatibility run."""
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from tokenhub.docker_auth import enable


class TokenHubTest(unittest.TestCase):
    def test_matrix(self):
        matrix=json.loads(Path('experiment_matrix.json').read_text())
        pairs=[(a,m) for m,agents in matrix['models'].items() for a in agents]
        self.assertEqual(len(pairs),11)
        self.assertEqual(len(set(pairs)),11)
        self.assertEqual(matrix['models']['ac-ultra-5-5-standard'],['claude-code'])
        self.assertEqual(matrix['models']['og-6-2-astra-standard'],['codex'])
        self.assertEqual(set(matrix['models']),set(matrix['response_models']))
        for path in Path('tokenhub/adapters').glob('*.json'):
            rule=json.loads(path.read_text())
            self.assertIn((rule['agent'],rule['model']),pairs)
            self.assertEqual(path.stem,rule['agent']+'--'+rule['model'])

    @patch('tokenhub.docker_auth.requests.post')
    def test_single_renewal(self,post):
        session=Mock()
        session.headers={}
        old=session.request
        old.side_effect=[Mock(status_code=401),Mock(status_code=200)]
        post.return_value.json.return_value={'access_token':'test-only'}
        enable(session,{'DOCKER_API_USERNAME':'test','DOCKER_API_PAT':'test'})
        self.assertEqual(session.request('GET','https://public-api.docker.com/v0/sandboxes').status_code,200)
        self.assertEqual(session.headers['Authorization'],'Bearer test-only')
        self.assertEqual(old.call_count,2)
        post.assert_called_once()
