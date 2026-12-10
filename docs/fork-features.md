# Fork features

This fork (`arakasi1/sm-elite`) adds the features below to upstream SM-Elite. Each one is general and opt-in where it changes what a site sees (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md)): a site that configures nothing sees the stock page, apart from the general fixes marked as such. Each feature lands as one self-contained commit with its setting, docs and tests.

Each section names the feature, what it does, how to turn it on, and its settings.

<!-- One "## Feature name" section per feature, in the order they landed. Keep every entry when merging. -->

## Side panel order and visibility

The side panel lists Last heard, then Find a node, then Favorites, then Voters (hidden when there are no voters, as before). Find a node and Favorites show only to users who can control a node: operators and admins. Viewers and visitors who are not signed in see Last heard and Voters.

This is a general fix, so it applies to every site (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions"). There is no setting. Favorites are still read from the `[favorites]` folder as before, and the Display menu only offers the two panels to users who can see them.
