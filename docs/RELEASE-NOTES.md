# Release Notes

## v1.5.0 — 2026-12-11

<!-- release-notes-skill: generated-through=982ce0414c777afefc8e6daa6033b60993500cf1 -->

**New**

- Hosts can now list rewards as separate entries, with one box per reward and up to 20 in all. In Discord, each reward shows as its own spoiler. If they're too long to fit in the announcement, it shows a "View rewards" link to the game page instead.
- Cloning a game now keeps the original game's date and time. Before, it moved the game 14 days later. If that date has already passed, the form flags it as soon as it opens.
- The game editor now shows players in the same order as the game page and Discord. Saving keeps exactly the order the host arranged.
- In host-selected games with a waitlist, removing a confirmed player now leaves their seat open, so nobody from the waitlist is promoted without the host choosing them. "Add Participant" fills the first open seat.
- On the website, @mentions and #channels in a game's description and signup instructions now show as names, not raw text.

**Fixed**

- Fixed hosts getting stuck in a "Multiple matches found" loop when they typed a member's full name and other members' names started the same way. The exact match is now chosen automatically. Picking one of the suggestions also works on the next save, so the prompt no longer keeps coming back.
- Fixed saving a game whose description mentioned people or channels: saving could fail or drop the mentions, even when the host hadn't changed that text.
- Fixed a player getting no DM when they were moved to the waitlist because someone with a priority role joined.
- Members who have left the server now show as "unknown member" instead of "Unknown User" or a raw ID.
- Fixed long rewards stopping a game's Discord announcement from updating.

## v1.4.0 — 2026-11-13

<!-- release-notes-skill: generated-through=7e9d77cf755ab0486a3d86901d73b5671892ad25 -->

**New**

- Players now get a Discord DM when the host changes the details of a game that's already been announced. One DM goes out per edit, to everyone confirmed or on the waitlist. It lists what changed, with the old and new value for each, and links to the game. It covers changes to the start time, expected duration, location, or signup instructions. Changing only the title, description, or rewards doesn't send a DM.

**Fixed**

- Fixed the Participants header on a game turning purple and hard to read after a host clicked it. It now stays white.

## v1.3.0 — 2026-10-21

<!-- release-notes-skill: generated-through=4951b56da5c5d446e4e225d802010a7f4ba1bd37 -->

**New**

- Cloning a game is now a review-and-edit flow. First you choose what carries over (players, waitlist, and any confirmation deadlines). Then the full game form opens, pre-filled from the original, so you can change anything before the new game is created: title, description, date, location, signup settings, host, image, even the player list. The date starts two weeks after the original.
- Game descriptions can now be up to 4,000 characters (it was 2,000).
- Channel mentions are more forgiving. You can write a channel as `#name`, `<#name>`, or with stray spaces inside the brackets, like `<# name>`, and it becomes a proper channel link.

**Fixed**

- Fixed a mention typed with a stray `<` in front (for example `<@name` or `<#name`) being silently ignored. It now resolves, or is flagged so you can fix it.
- Fixed a confusing error when a game field was too long. The form now says which field and what the limit is.
- The error for a channel or thread link the bot can't see now explains why: the bot must have access, and private threads or channels it can't view can't be linked.
- The Seat Positions page now lists players by their Discord username first (then display name, then server nickname), so players with similar nicknames are easier to tell apart.
- Fixed the game form locking up when a game used a custom (non-preset) duration.

## v1.2.12 — 2026-09-14

<!-- release-notes-skill: generated-through=fd6080b2fdefaf5478a1a2457dcf8f4c76c20a7e -->

**New**

- Game cards now show the day of the week and a quick "in 3 hours" / "in 2 days" style hint for upcoming games, so it's easier to tell at a glance how soon a game is.
- Game cards show a colored border for your seating status: a solid teal border if you're seated, confirmed, or hosting, and a dashed amber border if you're on the waitlist.
- Hosts can now click the Participants header on a game to open a new **Seat Positions** page — a clean table of confirmed and waitlisted players in order.
- Discord role pings (e.g. @AL-games) are no longer sent for host-selected games, since those games aren't open for self-signup anyway — less notification noise.

**Fixed**

- Fixed a bug where editing an existing player's name on a game and saving would silently do nothing — your edit now actually saves.
- Fixed a crash when a host edited a game and mentioned someone who was already seated elsewhere in that game — they're now correctly moved to the new seat instead of the save failing.
- Fixed saving a game edit sometimes failing because of an unrelated, unnecessary re-check of the Location field — this could happen even when you hadn't touched Location at all (often showed up as "I removed a participant, clicked save, and nothing happened," with the real error hidden off-screen).
- Error messages on the create/edit game form now appear right next to the Save/Cancel buttons instead of at the top of the page, so you'll actually see them.
