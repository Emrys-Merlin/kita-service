# kita-service

kita-service is a weekly group post helper. Once a week it takes a PDF from a cloud folder
(pCloud, through rclone), renders its pages as images, optionally stamps them with a date or a
title, and sends **one Telegram post** to the operator's private chat: the page images as an
album with a short message, followed by the original PDF.

From the phone, the operator then forwards that post by hand to a messenger group and adds the
images to a shared photo album. kita-service never posts there itself —
[Decisions](explanation/decisions.md) explains why.

```mermaid
flowchart LR
  pcloud[(pCloud)] -- rclone --> fetch[Fetch this week's PDF]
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
