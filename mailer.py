"""SMTP delivery. No token links are written to logs or exposed by APIs."""
import os
import config
import smtplib
import ssl
import json
from email.message import EmailMessage
import urllib.error
import urllib.request
from urllib.parse import urlsplit


def configuration_issue():
    provider = os.getenv('MAIL_PROVIDER', 'smtp')
    if provider not in ('smtp', 'brevo'):
        return 'MAIL_PROVIDER 只能是 smtp 或 brevo'
    required = ['PUBLIC_BASE_URL', 'SMTP_FROM']
    required += ['SMTP_HOST'] if provider == 'smtp' else ['BREVO_API_KEY']
    if any(not os.getenv(name) for name in required):
        return '邮件配置不完整，请按说明填写发信服务和 PUBLIC_BASE_URL'
    parsed = urlsplit(os.environ['PUBLIC_BASE_URL'])
    if (parsed.scheme not in ('http','https') or not parsed.hostname or parsed.username or
            parsed.password or parsed.query or parsed.fragment or parsed.path not in ('','/')):
        return 'PUBLIC_BASE_URL 格式无效'
    if os.getenv('APP_ENV') == 'production' and parsed.scheme != 'https':
        return '正式环境发信链接必须使用 HTTPS'
    if any(c in os.environ['SMTP_FROM'] for c in '\r\n') or '@' not in os.environ['SMTP_FROM']:
        return 'SMTP_FROM 格式无效'
    if provider == 'smtp':
        if os.getenv('SMTP_SECURITY','starttls') not in ('ssl','starttls'):
            return 'SMTP_SECURITY 只能是 ssl 或 starttls'
        try:
            port = int(os.getenv('SMTP_PORT', '465' if os.getenv('SMTP_SECURITY') == 'ssl' else '587'))
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            return 'SMTP_PORT 必须为有效端口号'
        if os.getenv('SMTP_USERNAME') and not os.getenv('SMTP_PASSWORD'):
            return 'SMTP_USERNAME 已填写，但缺少专用授权码 SMTP_PASSWORD'
    return None


def configured():
    return config.email_auth_enabled() and configuration_issue() is None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RuntimeError('发信接口不允许重定向')


def send_message(email, subject, text):
    if not configured():
        raise RuntimeError('邮件服务尚未正确配置')
    if os.getenv('MAIL_PROVIDER','smtp') == 'brevo':
        body = json.dumps({'sender':{'email':os.environ['SMTP_FROM'],'name':'学序'},
                           'to':[{'email':email}],'subject':subject,'textContent':text}).encode('utf-8')
        request = urllib.request.Request('https://api.brevo.com/v3/smtp/email', data=body, method='POST',
            headers={'api-key':os.environ['BREVO_API_KEY'], 'Content-Type':'application/json', 'Accept':'application/json'})
        # Fixed endpoint + rejected redirects keep the credential on its intended service.
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=10) as response:
            result = json.loads(response.read(65536))
            if response.status != 201 or not result.get('messageId'):
                raise RuntimeError('发信服务未确认接收邮件')
        return
    message = EmailMessage()
    message['Subject'] = subject
    message['From'] = os.environ['SMTP_FROM']
    message['To'] = email
    message.set_content(text)
    mode = os.getenv('SMTP_SECURITY','starttls')
    cls = smtplib.SMTP_SSL if mode == 'ssl' else smtplib.SMTP
    kwargs = {'context':ssl.create_default_context()} if mode == 'ssl' else {}
    with cls(os.environ['SMTP_HOST'], int(os.getenv('SMTP_PORT', '465' if mode=='ssl' else '587')),
             timeout=10, **kwargs) as smtp:
        if mode == 'starttls':
            smtp.starttls(context=ssl.create_default_context())
        if os.getenv('SMTP_USERNAME'):
            smtp.login(os.environ['SMTP_USERNAME'],os.environ.get('SMTP_PASSWORD',''))
        refused = smtp.send_message(message)
        if refused:
            raise RuntimeError('发信服务未接收邮件')


def send_token(email, purpose, token):
    if not configured():
        raise RuntimeError("邮件服务尚未配置")
    base = os.environ["PUBLIC_BASE_URL"].rstrip("/")
    parsed = urlsplit(base)
    if parsed.scheme not in ("http","https") or not parsed.netloc or parsed.query or parsed.fragment:
        raise RuntimeError("PUBLIC_BASE_URL 配置无效")
    if os.getenv("APP_ENV") == "production" and parsed.scheme != "https":
        raise RuntimeError("正式环境须使用 HTTPS")
    label = "重置密码" if purpose=="reset" else "验证邮箱"
    link = f"{base}/#{purpose}-token={token}"
    send_message(email, f'学序 · {label}',
        f'请在浏览器打开以下链接以{label}：\n{link}\n\n链接只能使用一次。密码重置链接 30 分钟有效，验证邮箱链接 24 小时有效。\n如果不是你发起的操作，请忽略。')


def send_reset_notice(email):
    """A real notice without a reset token; account eligibility stays inside the mailbox."""
    send_message(email, '学序 · 密码找回申请',
        '我们收到了一次密码找回申请。这个邮箱目前不能通过该申请重置密码。\n'
        '请确认输入的是你的账号已验证邮箱；仍可登录时，可在账号设置中完成邮箱验证。\n'
        '本邮件不含重置链接，也不会修改任何账号。如果不是你发起的操作，请忽略。')
