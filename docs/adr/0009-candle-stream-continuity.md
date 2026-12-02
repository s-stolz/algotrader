# Mark interruptions in the candle stream

Put the interruption marker on the candle stream so consumers can order it against prices with a single cursor. Atomically retain the latest revisions of two distinct candle timestamps so a chart can join history to a quiet live stream even when the most recent minute received thousands of revisions.
