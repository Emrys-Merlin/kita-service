# kita-service

kita-service is a weekly group post helper. Once a week it takes a PDF from a cloud folder
(pCloud, through rclone), renders its pages as images, optionally stamps them with a date or a
title, and sends **one Telegram post** to the operator's private chat: the page images as an
album with a short message, followed by the original PDF.

From the phone, the operator then forwards that post by hand to a messenger group and adds the
images to a shared photo album. kita-service never posts there itself —
[Decisions](explanation/decisions.md) explains why.

When a PDF reaches the phone before it reaches pCloud, the operator sends it to the bot with
`/ingest`: kita-service uploads it to pCloud and sends the post back right away
([how it works](explanation/weekly-run.md#ingest-the-same-run-started-from-the-phone)). A PDF
put into the pCloud folder by hand is posted at once with `/check`
([how it works](explanation/weekly-run.md#check-the-same-run-started-from-the-chat)).

```mermaid
flowchart LR
  pcloud[(pCloud)] -- rclone --> fetch[Fetch new PDFs]
  fetch --> render[Render pages]
  render --> stamp[Stamp, optional]
  stamp --> send[One Telegram post:<br>album + message + PDF]
  send --> phone([Operator's phone])
  phone -. forward by hand .-> group[Messenger group]
  phone -. share sheet .-> album[Shared album]
```

!!! note "Work in progress"
    The pipeline is being built issue by issue on the
    [MVP milestone](https://github.com/Emrys-Merlin/kita-service/milestones). Pages marked
    "Not written yet" name the issue that fills them.

## Where to start

<div class="grid cards" markdown>

- **Learn** — [Tutorials](tutorials/index.md)

    Deploy kita-service from scratch: Telegram bot, rclone remote, Quadlet units.

- **Do** — [How-to guides](how-to/index.md)

    Run it locally, release, write docs.

- **Look up** — [Reference](reference/index.md)

    CLI, configuration, templates, deployment units.

- **Understand** — [Explanation](explanation/index.md)

    Why it works this way, and what one weekly run does.

</div>
