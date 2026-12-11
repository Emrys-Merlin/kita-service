# The weekly run

**Explanation** — background and reasons, not steps.

One run turns this week's PDF into one Telegram post. The steps below are the plan the MVP
issues implement; each step links to its reference page once it exists.

```mermaid
flowchart TD
  due{Due? config + state + now} -- no --> wait[Wait for the next tick]
  due -- yes --> fetch[1. Fetch this week's PDF with rclone]
  fetch --> seen{Already sent?<br>source hash in state}
  seen -- yes --> done[Nothing to do]
  seen -- no --> render[2. Render pages: pdftoppm, one JPEG per page]
  render --> stamp[3. Stamp, optional: text overlay with Pillow]
  stamp --> text[4. Render the message template]
  text --> send[5. Send: albums of up to 10 images,<br>message as caption, then the PDF]
  send --> record[6. Record every sent message]
  fetch -. failure .-> error[7. Short error message to the chat,<br>log, retry later]
  render -. failure .-> error
  send -. failure .-> error
```

1. **Fetch.** rclone copies this week's file from the configured remote into a work folder.
   *Which* file is this week's is a configurable rule: for example the newest file in a folder,
   a folder per ISO week, or a filename pattern.
2. **Render.** `pdftoppm` turns every page into a JPEG (150 dpi by default).
3. **Stamp.** Optionally, a short text — such as the date or the week — is drawn onto the first
   page or every page. The text is a template; the stamp can be switched off.
4. **Message.** The post's text is rendered from a template with values such as the date, the
   ISO week and the file name.
5. **Send.** The images go out as Telegram albums of at most ten, with the message as the
   caption of the first image; the original PDF follows as a document (switchable). See
   [Decisions](decisions.md#telegram-as-the-delivery-channel) for Telegram's limits.
6. **State.** The source file's identity and every sent message are recorded, so a retry, a
   restart or a catch-up run never sends the same thing twice and a half-finished run continues
   where it stopped.
7. **Errors.** If the file is missing or a step fails, the operator gets a short Telegram message
   and the failure is logged; the run is tried again later.

`--dry-run` runs steps 1–4 and writes the images and the message to a local folder instead of
sending them.
