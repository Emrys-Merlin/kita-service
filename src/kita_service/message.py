"""The post's text: the `[message] template` rendered for one PDF, checked against the caption
limit. Sending (and `once` without `--dry-run`) calls `render_message` the same way."""

from datetime import datetime

from kita_service.config import Config
from kita_service.templates import check_caption, template_values

MESSAGE_FILE = "message.txt"


def render_message(
    config: Config, now: datetime, *, file_name: str, pages: int, note: str = ""
) -> str:
    """The message for a PDF named `file_name` (no extension) with `pages` pages, at `now`.

    `TemplateRenderError` if the template fails or the text is longer than a Telegram caption;
    nothing must be sent then.
    """
    values = template_values(now, config.timezone, file_name=file_name, pages=pages, note=note)
    template = config.message.template
    return check_caption(template.render(values), template.where)


__all__ = ["MESSAGE_FILE", "render_message"]
