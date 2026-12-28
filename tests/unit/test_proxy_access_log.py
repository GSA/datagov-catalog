from pathlib import Path


def test_access_log_has_fields_logstack_needs_for_429s():
    config = Path("proxy/nginx.conf").read_text()

    for field in (
        '"$http_x_amzn_waf_detection"',
        'host:"$host"',
        'x_forwarded_for:"$http_x_forwarded_for"',
        'user_agent:"$http_user_agent"',
        'vcap_request_id:"$http_x_vcap_request_id"',
    ):
        assert field in config
