"""工具层唯一的成功/失败协议。"""
RETRYABLE = {'syntax_error': True, 'timeout': True, 'not_found': True,
             'invalid_input': True, 'forbidden': False, 'internal': False}


class ToolError(Exception):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def failure(kind, message):
    return {'ok': False, 'error': {'type': kind, 'message': str(message), 'retryable': RETRYABLE[kind]}}


def success(**fields):
    return {'ok': True, 'error': None, **fields}
