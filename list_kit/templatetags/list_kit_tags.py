from django import template

from list_kit.antispam import is_protection_enabled, issue_form_challenge

register = template.Library()


@register.inclusion_tag("list_kit/partials/_spam_fields.html")
def list_kit_spam_fields(collection):
    if not collection or not is_protection_enabled():
        return {"enabled": False}
    ctx = issue_form_challenge(collection.id)
    ctx["enabled"] = True
    return ctx
