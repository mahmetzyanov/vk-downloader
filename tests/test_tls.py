"""Проверки HTTPS на локальном сервере без подключения к VK."""
import contextlib
import io
import runpy
import ssl
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch


class TLS(unittest.TestCase):
    def test_message(self):
        import vk_video as app
        self.assertIn('HTTPS', app.error_message(Exception('[SSL: CERTIFICATE_VERIFY_FAILED]')))
        self.assertIn('HTTPS', app.error_message(Exception('CERT_TRUST_IS_UNTRUSTED_ROOT')))
        self.assertEqual(app.error_message(ValueError('Нет места')), 'Нет места')
        self.assertFalse(app.OPTIONS.get('nocheckcertificate'))

    @unittest.skipUnless(sys.platform == 'win32', 'Windows CryptoAPI')
    def test_windows_untrusted_server(self):
        import trustme
        import truststore
        server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)

        self.addCleanup(truststore.extract_from_ssl)
        output = io.StringIO()
        with patch.object(sys, 'argv', ['vk_video.py', '--check']), \
                patch('shutil.which', return_value='ffmpeg'), \
                contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as result:
            runpy.run_path('vk_video.py', run_name='__main__')
        self.assertEqual(result.exception.code, 0)
        self.assertIn('Windows CryptoAPI', output.getvalue())
        self.assertIs(ssl.SSLContext, truststore.SSLContext)

        import vk_video as app
        from yt_dlp.networking.exceptions import CertificateVerifyError

        self.assertIn('no-certifi', app.OPTIONS['compat_opts'])
        ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        with HTTPServer(('127.0.0.1', 0), BaseHTTPRequestHandler) as server:
            trustme.CA().issue_cert('127.0.0.1').configure_cert(server_ctx)
            server.socket = server_ctx.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with app.YoutubeDL(dict(app.OPTIONS, proxy='', socket_timeout=5)) as client:
                    with self.assertRaises(CertificateVerifyError):
                        client.urlopen(f'https://127.0.0.1:{server.server_port}/')
            finally:
                server.shutdown()
                thread.join()
