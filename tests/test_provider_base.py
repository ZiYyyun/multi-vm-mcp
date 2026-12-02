from vm_mcp.providers.base import decode_output


def test_decode_utf8():
    assert decode_output("你好，世界".encode()) == "你好，世界"


def test_decode_gbk_fallback():
    assert decode_output("磁盘已满".encode("gbk")) == "磁盘已满"


def test_decode_empty():
    assert decode_output(b"") == ""
