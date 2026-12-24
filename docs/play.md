# Play with Claude

Glitnir is a free rules referee for fifth edition adventures. Claude tells the story and plays
the people in it. Glitnir rolls the dice, does the arithmetic, runs the fights and remembers your
characters. You sign in with a free [Tapestria](https://tapestria.quest) account, so that your
campaigns are there in every chat. Rules questions and dice work without one.

## Connect

1. Open Claude's [Connectors page](https://claude.ai/customize/connectors). In the app, choose
   **Plugins** in the sidebar, or **Customize** and then **Connectors**.
2. If Glitnir is in the list, add it, and go on with step 5. If it isn't, choose **Add**, then
   **Add custom connector**, and paste this address:

    ```text
    https://mcp.tapestria.quest/mcp
    ```

3. Under **Sign-in method**, choose **OAuth**, with **Claude's OAuth client (CIMD)**.
4. Under **Other options**, open the menu with the three dots and turn on **Sign in when needed**.
   Then choose **Add**.
5. In a new chat, press **+**, choose **Connectors** or **Plugins**, and turn Glitnir on. Then ask
   for a game. Claude asks you to sign in when the first campaign begins.

A free Claude account can have one custom connector. On a Team or Enterprise plan, an owner of the
organization has to add it first.

For now, only Claude's own apps can sign in to Glitnir. To use another app, or to run
the server on your own computer, see [Run your own server](mcp.md).

## Start a game

Copy one of these into a new chat:

> Start a solo fifth edition adventure for me. I'm a level 1 dwarf cleric, and you pick the rest.
> Open in a tavern where something is about to go wrong.

> Add a level 5 elf wizard who knows Fireball to my campaign. On a forest road, three wolves come at
> the party from a distance. The wizard casts Fireball first.

> What does Fireball do in the fifth edition rules if I cast it with a level 5 slot? Roll its damage.

## Go on in another chat

Say "Continue my campaign". Claude finds it on your account, even in the middle of a fight. Only
your account can open it.

To delete a campaign, ask Claude to delete it by its name. That can't be undone.

## What Glitnir keeps track of

- **Characters** from level 1 to 20: Hit Points, Armor Class, skills, spells, spell slots and
  features.
- **Belongings:** gold, equipment and magic items, including new ones that Claude invents.
- **Fights** against more than 300 monsters, on nine maps, from an open field to a cave or a
  crowded tavern. Glitnir plays the monsters. You choose what your heroes do.
- **Rulings:** when the rules can't decide something, Claude can, and the reply says so.

It covers the rules in the System Reference Document 5.2, not other published books. Some spells,
items and class features aren't automated yet. For a spell or an item, Glitnir gives Claude the
rules text to apply. A feature it can't run is refused, and Claude can look up its text. See
[What isn't covered](mcp.md#what-isnt-covered).

## If something goes wrong

**"Needs you to sign in", but no sign-in page opens.**
:   The connector was added without sign-in, and Claude can't change that afterwards. Remove it, then add
    it again with steps 2 to 4 above.

**My campaign isn't there.**
:   You may be signed in with another account. Disconnect Glitnir in Claude's settings, connect it
    again and sign in with the other one.

**Claude rolls dice or decides hits by itself.**
:   Say "Use Glitnir for that roll."

**"Too many calls for this campaign."**
:   Wait a minute and go on.

**A fight closed by itself.**
:   The reply says why. Usually Glitnir was updated in the middle of it, or neither side could finish
    the fight. The characters keep what they had after their last action.

**A rule looks wrong.**
:   Write to [support@tapestria.quest](mailto:support@tapestria.quest) with the rule and what
    happened, or [open an issue](https://github.com/tapestria/nat20/issues).

For what we store and how to have it deleted, see the [privacy policy](privacy.md).
