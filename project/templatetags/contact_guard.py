from django import template

from project.contact_guard import HONEYPOT_FIELD, TOKEN_FIELD, make_form_token

register = template.Library()


@register.simple_tag
def contact_form_token() -> str:
    return make_form_token()


@register.simple_tag
def contact_honeypot_name() -> str:
    return HONEYPOT_FIELD


@register.simple_tag
def contact_token_name() -> str:
    return TOKEN_FIELD
