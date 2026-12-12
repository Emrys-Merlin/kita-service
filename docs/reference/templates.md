# Templates

**Reference** — exact facts to look up.

!!! note "Not written yet"
    The templates arrive with their issues: the stamp text with
    [#3](https://github.com/Emrys-Merlin/kita-service/issues/3), the message with
    [#4](https://github.com/Emrys-Merlin/kita-service/issues/4), the error message and the
    "no new PDF this week" notice with
    [#7](https://github.com/Emrys-Merlin/kita-service/issues/7), and the file name an ingested
    PDF is stored under (`2026-KW50_<original name>.pdf` by default) with
    [#11](https://github.com/Emrys-Merlin/kita-service/issues/11). The file selection uses no
    template. All templates are
    [Jinja2](https://jinja.palletsprojects.com/en/stable/templates/) templates (`{{ date }}`,
    `{% if pages > 10 %}…{% endif %}`). A variable a template cannot use is an error when the
    config is loaded, not an empty string at run time.
