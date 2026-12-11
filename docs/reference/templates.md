# Templates

**Reference** — exact facts to look up.

!!! note "Not written yet"
    The templates arrive with their issues: the file-selection names with
    [#2](https://github.com/Emrys-Merlin/kita-service/issues/2), the stamp text with
    [#3](https://github.com/Emrys-Merlin/kita-service/issues/3), the message with
    [#4](https://github.com/Emrys-Merlin/kita-service/issues/4) and the error message with
    [#7](https://github.com/Emrys-Merlin/kita-service/issues/7). All of them are
    [Jinja2](https://jinja.palletsprojects.com/en/stable/templates/) templates (`{{ date }}`,
    `{% if pages > 10 %}…{% endif %}`). A variable a template cannot use is an error when the
    config is loaded, not an empty string at run time.
