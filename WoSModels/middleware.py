from django.utils.deprecation import MiddlewareMixin
import logging

logger = logging.getLogger(__name__)

class SecurityHeadersMiddleware(MiddlewareMixin):
    """
    Adds consistent, production-safe security headers without blocking common external resources.
    """
    def process_response(self, request, response):
        # Basic protections
        response['X-XSS-Protection'] = '1; mode=block'
        response['X-Content-Type-Options'] = 'nosniff'
        response['X-Frame-Options'] = 'DENY'
        response['Referrer-Policy'] = 'strict-origin-when-cross-origin'

        # Allow external images, fonts, and styles from trusted sources
        response['Content-Security-Policy'] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' 'unsafe-eval' https:; "
            "style-src 'self' 'unsafe-inline' https:; "
            "img-src 'self' data: https:; "
            "font-src 'self' https:; "
            "connect-src 'self' https:; "
            "media-src 'self' https:; "
            "object-src 'none'; "
            "frame-ancestors 'none';"
        )

        return response


class SecurityLoggingMiddleware(MiddlewareMixin):
    """
    Logs security-related events
    """
    def process_request(self, request):
        user_agent = request.META.get('HTTP_USER_AGENT', '')

        # Log potential bot activity (optional — you can remove this too if preferred)
        suspicious_agents = ['bot', 'crawler', 'spider', 'scraper']
        if any(agent in user_agent.lower() for agent in suspicious_agents):
            logger.info(f"Bot-like user agent: {user_agent} on {request.path}")

        # Log weird access to non-.zip /worlds/ URLs
        if '/worlds/' in request.path and not request.path.endswith('.zip'):
            logger.warning(f"Unusual world access attempt: {request.path} from {request.META.get('REMOTE_ADDR')}")

    def process_response(self, request, response):
        if response.status_code == 403:
            logger.warning(f"403 Forbidden: {request.path} from {request.META.get('REMOTE_ADDR')}")
        if response.status_code >= 500:
            logger.error(f"Server error {response.status_code}: {request.path}")
        return response
