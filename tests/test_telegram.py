import unittest
from unittest.mock import patch

import requests
from prime.telegram import TelegramError, send_message


class TelegramTests(unittest.TestCase):
    @patch('prime.telegram.requests.post')
    def test_success(self, post):
        post.return_value.status_code = 200
        post.return_value.json.return_value = {'ok': True, 'result': {'message_id': 42}}
        self.assertEqual(send_message('secret', '-1001', 'Тест'), 42)
        post.assert_called_once_with('https://api.telegram.org/botsecret/sendMessage', json={'chat_id': '-1001', 'text': 'Тест'}, timeout=10)

    @patch('prime.telegram.requests.post')
    def test_failures(self, post):
        for status, body in [(403, {}), (200, {'ok': False}), (200, {'ok': True, 'result': {}})]:
            with self.subTest(status=status, body=body):
                post.return_value.status_code = status
                post.return_value.json.return_value = body
                with self.assertRaises(TelegramError):
                    send_message('secret', '-1001', 'Тест')
        post.return_value.json.side_effect = ValueError('invalid JSON')
        with self.assertRaises(TelegramError):
            send_message('secret', '-1001', 'Тест')

    @patch('prime.telegram.requests.post', side_effect=requests.Timeout('secret'))
    def test_timeout(self, post):
        with self.assertRaises(TelegramError) as error:
            send_message('secret', '-1001', 'Тест')
        self.assertNotIn('secret', str(error.exception))
        post.assert_called_once()

    @patch('prime.telegram.requests.post')
    def test_invalid_input(self, post):
        for args in [('', '-1001', 'Тест'), ('secret', '', 'Тест'), ('secret', '-1001', ''), ('secret', '-1001', 'x' * 4097)]:
            with self.assertRaises(TelegramError):
                send_message(*args)
        post.assert_not_called()
