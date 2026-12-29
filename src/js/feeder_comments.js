/**
 * The jokes !feeders puts next to each player, grouped by how bad the KDA was.
 *
 * To add one, put a new line in the matching list. A game gets the first group
 * whose `below` is higher than its KDA, so keep the groups in ascending order.
 * Five or more per group means no joke appears twice in the same message.
 *
 * Which games are listed at all is decided by MAX_KDA and MIN_DEATHS in
 * src/python/match_history.py.
 */
const FEEDER_COMMENTS = [
    {
        below: 0.2, // e.g. 0/9/1
        comments: [
            'Life in prison, no parole',
            'The enemy team sent a thank-you card',
            'Uninstall the game, then the OS',
            'Riot owes your team an apology',
            'An AFK would have helped more',
            'EFCC has been informed',
            'SWAT is on the way, don\'t resist',
        ],
    },
    {
        below: 0.4, // e.g. 1/11/3
        comments: [
            'Take him to court',
            'Sue him',
            'Bail denied',
            'Guilty on all counts',
            'Even the lawyer walked out',
            'The jury needed 10 seconds',
        ],
    },
    {
        below: 0.6, // e.g. 1/6/2
        comments: [
            'Ticket his account',
            'Was the monitor on?',
            'Licence to play ranked: suspended',
            'Sentenced to 50 normal games',
            'The enemy carry says thanks',
            'Worth less gold than a cannon minion',
        ],
    },
    {
        below: Infinity, // Everything else on the list, e.g. 3/8/3
        comments: [
            'Let off with a warning',
            'Pay the fine and go home',
            'It was lag, allegedly',
            'Already blaming the jungler',
            'Back to bot games',
            'We are watching you',
        ],
    },
];

/** The comment for a KDA. A different `turn` gives a different joke. */
function feederComment(kda, turn) {
    const { comments } = FEEDER_COMMENTS.find((group) => kda < group.below);
    return comments[turn % comments.length];
}

module.exports = { FEEDER_COMMENTS, feederComment };
