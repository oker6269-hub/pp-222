from __future__ import annotations

import pytest

from handoff.proxies import ProxyInputError, ProxyPool, parse_proxy_lines


def test_parses_supported_url_schemes_and_aliases():
    endpoints = parse_proxy_lines(
        "\n".join(
            [
                "socks5://user:pass@proxy.example:1080",
                "socket5://user:pass@proxy.example:1081",
                "http://proxy.example:8080",
                "https://user:pass@proxy.example:8443",
            ]
        )
    )
    assert [item.scheme for item in endpoints] == ["socks5", "socks5", "http", "https"]
    assert endpoints[0].safe_label == "socks5://proxy.example:1080"
    assert "user" not in endpoints[0].safe_label


def test_auto_uses_socks5h_for_supplier_bare_format():
    endpoint = parse_proxy_lines(
        "us.arxlabs.io:3010:USER-region-BR-sid-abc:secret",
        default_scheme="auto",
    )[0]
    assert endpoint.scheme == "socks5h"
    assert endpoint.url.startswith("socks5h://")


def test_explicit_scheme_is_not_overridden_by_auto():
    endpoint = parse_proxy_lines(
        "socks5://USER:secret@proxy.example:1080",
        default_scheme="auto",
    )[0]
    assert endpoint.scheme == "socks5"


def test_parses_host_port_user_password_in_required_order():
    endpoint = parse_proxy_lines(
        "us.rrp.example:10000:USER-zone-custom-region-BR-session-1234:secret",
        default_scheme="socks5",
    )[0]
    assert endpoint.url == (
        "socks5://USER-zone-custom-region-BR-session-1234:secret@us.rrp.example:10000"
    )


def test_password_colon_is_encoded_and_duplicates_are_removed():
    endpoints = parse_proxy_lines(
        "# pool\r\nproxy.example:1080:user:pa:ss\r\n\r\nproxy.example:1080:user:pa:ss\r\n"
    )
    assert len(endpoints) == 1
    assert "pa%3Ass" in endpoints[0].url


def test_pool_round_robins_without_cross_pool_state():
    first = ProxyPool(parse_proxy_lines("a.example:1\nb.example:2"))
    second = ProxyPool(parse_proxy_lines("c.example:3\nd.example:4"))
    assert [first.pick(i).host for i in range(1, 6)] == ["a.example", "b.example", "a.example", "b.example", "a.example"]
    assert [second.pick(i).host for i in range(1, 4)] == ["c.example", "d.example", "c.example"]


@pytest.mark.parametrize(
    "value",
    ["missing", "host:notaport", "ftp://host:21", "host:70000", "host:80:user:"],
)
def test_rejects_invalid_proxy_without_echoing_input(value):
    with pytest.raises(ProxyInputError) as captured:
        parse_proxy_lines(value)
    assert "第 1 行" in str(captured.value)
    assert value not in str(captured.value)
