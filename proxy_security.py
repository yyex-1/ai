"""Honor forwarding headers only at an explicitly trusted network boundary."""
import ipaddress

from starlette.middleware.trustedhost import TrustedHostMiddleware


class TrustedProxyMiddleware:
    def __init__(self, app, networks=()):
        self.app = app
        self.networks = networks

    def is_trusted(self, host):
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            return False
        return any(address in network for network in self.networks if network.version == address.version)

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http' and scope.get('client'):
            scope = dict(scope)
            peer = scope['client'][0]
            scope['xuexu.peer'] = peer
            # Uvicorn forwarding is disabled; this is always the original peer.
            if self.is_trusted(peer):
                headers = scope.get('headers', [])
                forwarded = [v.decode('latin-1') for k,v in headers if k.lower() == b'x-forwarded-for']
                if len(forwarded) == 1 and len(forwarded[0]) <= 1024:
                    chain = [part.strip() for part in forwarded[0].split(',')]
                    try:
                        chain = [str(ipaddress.ip_address(part)) for part in chain]
                    except ValueError:
                        chain = []
                    # Rightmost non-trusted hop, ignoring user-supplied left prefixes.
                    for hop in reversed(chain):
                        if not self.is_trusted(hop):
                            scope['client'] = (hop, 0)
                            break
                proto = [v for k,v in headers if k.lower() == b'x-forwarded-proto']
                if len(proto) == 1 and proto[0] in (b'http', b'https'):
                    scope['scheme'] = proto[0].decode('ascii')
        await self.app(scope, receive, send)
