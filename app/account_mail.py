import hashlib
import logging
import secrets
from datetime import timedelta
from smtplib import SMTPException

from django.conf import settings
from django.contrib.auth.forms import PasswordResetForm
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from django.utils.translation import get_language, gettext_lazy as _, override

from .models import RegistroPendiente, Usuario


logger = logging.getLogger(__name__)


def token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def queue_account_email(task, email, **extra):
    if settings.DEVELOPMENT:
        task(email, **extra)
        return
    import django_rq

    queue = django_rq.get_queue("account_mail", commit_mode="auto")
    queue.enqueue(
        task,
        email,
        language=get_language(),
        **extra,
        description=task.__name__,
        ttl=300,
        result_ttl=0,
        failure_ttl=300,
    )


def deliver_link(email, subject, explanation, route, *, language=None, **kwargs):
    with override(language or get_language()):
        link = settings.PUBLIC_BASE_URL + reverse(route, kwargs=kwargs)
        notice = _("If you didn't make this request, you can ignore this message.")
        body = f"{explanation}\n\n{link}\n\n{notice}\n"
        subject = str(subject)
    try:
        send_mail(subject, body, None, [email])
    except (SMTPException, OSError):
        logger.warning("No se pudo entregar un correo de cuenta.")
        return False
    return True


def send_registration_email(email, language=None, next_url=""):
    if Usuario.objects.filter(email=email).exists():
        return

    token = secrets.token_urlsafe(32)
    registration = RegistroPendiente.objects.create(
        token_hash=token_digest(token),
        email=email,
        next_url=(next_url or "")[:300],
        expires_at=timezone.now() + timedelta(seconds=settings.REGISTRATION_LINK_TIMEOUT),
    )
    delivered = deliver_link(
        email,
        _("SoplaX — Confirm your email"),
        _("Confirm your email to complete your registration. This link expires in 30 minutes."),
        "register_token",
        language=language,
        token=token,
    )
    if not delivered:
        registration.delete()


def send_password_reset_email(email, language=None):
    user = next(PasswordResetForm().get_users(email), None)
    if user is None or user.email != email:
        return
    deliver_link(
        user.email,
        _("SoplaX — Reset your password"),
        _("Use this link to change your password. This link expires in 30 minutes."),
        "password_reset_confirm",
        language=language,
        uidb64=urlsafe_base64_encode(force_bytes(user.pk)),
        token=default_token_generator.make_token(user),
    )
