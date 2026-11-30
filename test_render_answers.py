import shutil
import unittest
from unittest.mock import patch

from render_answers import render_answers


class AnswerRenderingTest(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(shutil.which('pandoc'), 'Pandoc is optional')
    async def test_markdown_math_and_literal_code(self):
        text = (r'**Energy**: $E=mc^2$, \(x_1\).' + '\n\n' +
                r'\[\frac{1}{2}\]' + '\n\n$$a+b$$\n\n```text\n$x$\n```')
        answers = [{'text':text}]
        await render_answers(answers)
        self.assertEqual(answers[0]['text'], text)
        html = answers[0]['markup']
        self.assertIn('<strong>Energy</strong>', html)
        self.assertEqual(html.count('<math '), 4)
        self.assertIn('<mfrac>', html)
        self.assertIn('<code>$x$</code>', html)

    async def test_plain_text_fallback(self):
        answers = [{'text':'**original**'}]
        with patch('render_answers.shutil.which', return_value=None):
            await render_answers(answers)
        self.assertEqual(answers,[{'text':'**original**'}])