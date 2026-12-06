import httpx

from mailroom.accounts import ServerSettings
from mailroom.autoconfig import detect

XML = """<?xml version="1.0"?><clientConfig version="1.1"><emailProvider id="fast.com">
<incomingServer type="pop3"><hostname>pop.fast.com</hostname><port>995</port><socketType>SSL</socketType>
<username>%EMAILADDRESS%</username></incomingServer>
<incomingServer type="imap"><hostname>imap.fast.com</hostname><port>993</port><socketType>SSL</socketType>
<username>%EMAILLOCALPART%</username></incomingServer>
<outgoingServer type="smtp"><hostname>smtp.fast.com</hostname><port>587</port><socketType>STARTTLS</socketType>
<username>%EMAILADDRESS%</username></outgoingServer></emailProvider></clientConfig>"""


def client(routes):
    def handler(req):
        for prefix, resp in routes.items():
            if str(req.url).startswith(prefix):
                return resp() if callable(resp) else resp
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler))


def no_mx(domain):
    return []


def test_microsoft_domain_unsupported():
    d = detect("me@outlook.com", client({}), no_mx)
    assert d.unsupported == "microsoft" and d.options == []


def test_microsoft_mx_unsupported():
    d = detect("me@corp.com", client({}), lambda dom: ["corp-com.mail.protection.outlook.com"])
    assert d.unsupported == "microsoft"


def test_gmail_app_password_note():
    d = detect("me@gmail.com", client({}), no_mx)
    assert d.note == "gmail_app_password" and d.imap == ServerSettings("imap.gmail.com", 993, "ssl")
    assert d.smtp == ServerSettings("smtp.gmail.com", 465, "ssl") and d.options == ["imap"]


def test_google_workspace_by_mx():
    d = detect("me@shop.com", client({}), lambda dom: ["aspmx.l.google.com"])
    assert d.note == "gmail_app_password"


def test_hostinger_mx_offers_token():
    d = detect("me@shop.com", client({}), lambda dom: ["mx1.hostinger.com", "mx2.hostinger.com"])
    assert d.options == ["hostinger", "imap"]
    assert d.imap == ServerSettings("imap.hostinger.com", 993, "ssl")
    assert d.smtp == ServerSettings("smtp.hostinger.com", 465, "ssl")


def test_ispdb():
    d = detect("me@fast.com", client({"https://autoconfig.thunderbird.net/v1.1/fast.com": httpx.Response(200, text=XML)}), no_mx)
    assert d.imap == ServerSettings("imap.fast.com", 993, "ssl")
    assert d.smtp == ServerSettings("smtp.fast.com", 587, "starttls")
    assert d.username == "me" and d.note == ""


def test_domain_autoconfig_after_ispdb_miss():
    d = detect("me@fast.com", client({"https://autoconfig.fast.com/mail/config-v1.1.xml": httpx.Response(200, text=XML)}), no_mx)
    assert d.imap.host == "imap.fast.com"


def test_ispdb_plain_server_skipped():
    xml = XML.replace("<socketType>SSL</socketType>\n<username>%EMAILLOCALPART%", "<socketType>plain</socketType>\n<username>%EMAILLOCALPART%")
    d = detect("me@fast.com", client({"https://autoconfig.thunderbird.net/v1.1/fast.com": httpx.Response(200, text=xml)}), no_mx)
    assert d.imap == ServerSettings("imap.fast.com", 993, "ssl") and d.note == "guessed"


def test_doctype_rejected():
    xml = '<!DOCTYPE x [<!ENTITY a "b">]>' + XML
    d = detect("me@fast.com", client({"https://autoconfig.thunderbird.net/v1.1/fast.com": httpx.Response(200, text=xml)}), no_mx)
    assert d.note == "guessed"


def test_uppercase_address_lowercased():
    d = detect("Me@Gmail.COM", client({}), no_mx)
    assert d.address == "me@gmail.com" and d.username == "me@gmail.com"


def test_http_error_falls_through_to_guess():
    def boom():
        raise httpx.ConnectError("down")
    d = detect("me@odd.org", client({"https://": boom}), no_mx)
    assert d.imap == ServerSettings("imap.odd.org", 993, "ssl")
    assert d.smtp == ServerSettings("smtp.odd.org", 465, "ssl") and d.note == "guessed"
