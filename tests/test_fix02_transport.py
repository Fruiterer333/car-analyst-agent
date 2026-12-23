"""B9：真实 SDK/HTTP 协议栈 + 假网络流；无 socket、网络请求或真实等待。"""
from types import SimpleNamespace

import httpcore2
import httpx2
import openai
import pytest


class OfflineStream:
    def __init__(self, fail_read=False):
        body = b'{"id":"offline","choices":[]}'
        header = f'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n'.encode()
        self.chunks = [header, *[bytes([byte]) for byte in body]]
        self.fail_read = fail_read
        self.elapsed = 0.0
        self.timeouts = []
        self.closed = False

    def read(self, max_bytes, timeout=None):
        self.timeouts.append(timeout)
        self.elapsed += .09
        if self.fail_read and len(self.timeouts) == 2:
            raise httpcore2.ReadTimeout('offline read timeout')
        return self.chunks.pop(0)

    def write(self, buffer, timeout=None):
        pass

    def close(self):
        self.closed = True

    def get_extra_info(self, info):
        return False if info == 'is_readable' else None


@pytest.mark.parametrize('fail_read', [False, True])
def test_b9_sdk_phase_timeout_and_connection_cleanup(fail_read):
    stream = OfflineStream(fail_read)
    transport = httpx2.HTTPTransport()
    # 替换最低层网络后端，上层保留 httpcore2、httpx2、OpenAI 的实际实现。
    transport._pool._network_backend = SimpleNamespace(connect_tcp=lambda **kw: stream)
    with httpx2.Client(transport=transport, trust_env=False) as http:
        with openai.OpenAI(api_key='offline', base_url='http://offline.invalid/v1',
                           http_client=http, max_retries=0, timeout=.1) as sdk:
            if fail_read:
                with pytest.raises(openai.APITimeoutError) as error:
                    sdk.chat.completions.create(model='fake', messages=[])
                assert isinstance(error.value.__cause__, httpx2.ReadTimeout)
                # 在显式关闭 client 之前，异常路径已关闭底层流。
                assert stream.closed
            else:
                reply = sdk.chat.completions.create(model='fake', messages=[])
                assert reply.id == 'offline'
                assert stream.elapsed > .1 * 20
                assert not stream.closed  # 正常完整响应可复用连接。
            assert stream.timeouts and all(t == .1 for t in stream.timeouts)
    assert stream.closed
