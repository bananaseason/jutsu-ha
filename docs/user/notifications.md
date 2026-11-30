# Notifications and Telegram

Jutsu TV can tell you when a followed anime gets a new episode, send a digest, warn about login problems and report
playback results. It sends them to **notification channels** you add yourself. A channel is one of:

| Channel | Gets | Can control the TV |
|---|---|---|
| Telegram chat | text with buttons (for example "Watch") | yes, with sentences like "watch Frieren" |
| `notify` entity | plain text (a phone with the Home Assistant app, or any other notify entity) | no |
| `notify` service (older style) | plain text with the title "Jutsu TV" | no |

You can add as many channels as you like, so a partner or a friend can have their own chat with their own selection of
notifications. Each channel picks its own notifications.

## Telegram

Telegram goes through Home Assistant's own **Telegram bot** integration. Jutsu TV does not need a token of its own.

### 1. Create a bot

1. In Telegram, open a chat with [@BotFather](https://t.me/BotFather) and send `/newbot`.
2. Choose a name and a username for the bot. BotFather answers with the bot's **API token**. Keep it private: anyone
   with the token controls the bot.
3. Open your new bot in Telegram and send it any message, for example `/start`. Telegram does not let bots start a
   conversation, so this step is required.

### 2. Add the bot to Home Assistant

1. In Home Assistant open **Settings > Devices & services > Add integration** and choose **Telegram bot**.
2. Pick the platform (polling needs nothing else; webhooks need a public HTTPS address) and paste the API token.
3. On the bot's integration page choose **Add allowed chat ID**. Home Assistant shows the most recent chat that wrote to
   the bot and links a helper bot that tells you the ID of any chat. For a group, add the bot to the group, send a
   message there and use the group's ID (a negative number). Only chats added here can talk to the bot or receive its
   messages.

Add one allowed chat per person or group that should be able to use Jutsu TV. In a group, make the bot an admin or turn
privacy mode off in BotFather (`/setprivacy`), so that plain-text commands reach it; with privacy mode on, a bot in a group
sees only slash commands and replies to its own messages.

### 3. Add the channel to Jutsu TV

1. Open **Settings > Devices & services > Jutsu TV** and choose **Add notification channel**.
2. Pick **Telegram chat**. With more than one bot you choose the bot first.
3. Choose the chat (the list shows the chats you added to the bot as an **Allowed chat ID**), name the channel and
   decide whether the chat may give commands. Jutsu TV sends a short test message to the chat.
4. Tick the notifications this chat should get (see the list below).

To change anything later, open the channel on the integration page and choose **Reconfigure**.

### Commands in the chat

With **Accept commands from this chat** on, the chat controls the TV in Russian or English. A few examples:

- «смотри Ван Пис», "watch One Piece": start the anime on the default TV.
- «смотри Ван Пис 12 серия в спальне»: an episode on a named TV (the room words of your TVs).
- «продолжи» / "continue", «стоп» / "stop", «следующая»: control what is playing.
- «что я смотрю», «недавнее», «серии Ван Пис»: lists with buttons you can tap.
- «добавь Фрирен в очередь»: put an anime on your jut.su queue.

Buttons under a list edit the message in place; "Watch" and episode buttons start playback and show a short toast.

### One chat for Jutsu TV and an AI assistant

A chat can be shared with another assistant. Jutsu TV only answers texts that are anime commands. Every other text is
**not answered**; it is fired as the event `jutsu_tv_unhandled_text` and your automation decides what happens. The event
data has the original fields of the Telegram bot event plus:

| Field | Meaning |
|---|---|
| `text` | the message (for a slash command: the command and its arguments) |
| `chat_id`, `user_id`, `user_name` | who wrote and where |
| `message_id` | the Telegram message id |
| `channel` | the name of the Jutsu TV channel that received it |
| `config_entry_id` | the Telegram bot's config entry, needed to answer through the same bot |

Trigger the assistant on this event instead of `telegram_text`, so the two never answer the same message twice:

```yaml
automation:
  - alias: Jutsu TV chat to Assist
    triggers:
      - trigger: event
        event_type: jutsu_tv_unhandled_text
    actions:
      - action: conversation.process
        data:
          text: "{{ trigger.event.data.text }}"
          agent_id: conversation.home_assistant
        response_variable: answer
      - action: telegram_bot.send_message
        data:
          config_entry_id: "{{ trigger.event.data.config_entry_id }}"
          chat_id: "{{ trigger.event.data.chat_id }}"
          message: "{{ answer.response.speech.plain.speech }}"
```

Replace `conversation.home_assistant` with any conversation agent you use. Chats without **Accept commands** are
ignored completely: no reply and no event.

## Phones and other notify targets

For people without Telegram, add a **notify entity** channel.

1. Install the Home Assistant Companion app on the phone and sign in. The app creates a notify entity such as
   `notify.<your phone>`.
2. In Jutsu TV choose **Add notification channel**, then **Notify entity**, pick the entity and name the channel.
3. Tick the notifications.

Messages arrive as plain text. Older notify services (`notify.mobile_app_<phone>`, `notify.notify` and the like) work
through **Notify service**: enter the service name (with or without `notify.`). Notify channels never receive buttons
and cannot give commands.

## What you can receive

The names are the ones on the form.

| Notification | Sent when | On by default |
|---|---|---|
| New episode of a followed anime | a followed anime got a new episode | yes |
| Digest after quiet hours | episodes held back by quiet hours, as one message when they end | yes |
| Sign-in problems | the jut.su sign-in failed or has to be repeated, and the recovery | yes |
| Next up (end of an episode, countdown) | an episode ended; the countdown to the next one | yes |
| Last released episode watched | the last released episode of an anime ended | yes |
| Next episode did not start | autoplay could not start the next episode | yes |
| Replies to voice commands (Telegram only) | lists produced by a voice command | yes |
| Playback started | an episode starts on a TV | no |
| Playback failed | the TV or the site could not start an episode | no |

Replies to your own commands in a chat are not notifications: they always go back to the chat that asked, whatever is
ticked.

## Quiet hours

In the integration's options, set the quiet hours window (default 00:00 to 08:00). Inside it, **New episode**
messages are held and sent as one **Digest** when the window ends, so nothing is lost and nobody is woken up. Replies
to commands, login problems and failures are never held. The window is shared by all channels.

## Troubleshooting

- **"Home Assistant has no Telegram bot yet"**: add the Telegram bot integration first (section 2).
- **"This chat is not an allowed chat of the bot"**: add the chat as an **Allowed chat ID** in the Telegram bot
  integration (Settings > Devices & services > Telegram bot), then try again.
- **"Telegram did not accept the test message"**: the text in brackets is Telegram's own answer. The usual causes are a
  bot that never received a message from you (send it `/start` from that chat) and a bot that is not loaded in Home
  Assistant.
- **The chat gets the test message but ignores my sentences**: check that **Accept commands from this chat** is on for
  the channel. A text that is not recognized as an anime command is not answered: it arrives as the event
  `jutsu_tv_unhandled_text` (see above). Start the sentence with «смотри» or add the word «аниме» ("watch ...",
  «смотри фрирен», «аниме фрирен»), and make sure the chat is one of the bot's allowed chats. Messages from other chats
  are ignored by design. In a group, see the privacy mode note in section 2.
- **No new-episode messages at night**: quiet hours hold them until the digest (see [Quiet hours](#quiet-hours)); raise
  or lower the window in the options.
- **Nothing arrives on the phone**: send a message from Developer tools > Actions with `notify.send_message` to the
  same entity. If that fails too, the problem is the Companion app, not Jutsu TV.
- Failures to deliver are logged as `event=notify.failed` with the channel name; enable debug logging for
  `custom_components.jutsu_tv` for more.
