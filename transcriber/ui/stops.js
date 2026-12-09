// Ramsey stop reasons (from feat/ramsey ramsey.decide()) -> plain-language notice.
// Kept as strict JSON between the markers so tests can parse it.
'use strict';
window.RAMSEY_STOPS = /*STOPS-BEGIN*/{
  "drm": "This lesson is copy-protected and has no captions we can read. Nothing was recorded.",
  "drm_unknown": "We couldn't confirm this lesson isn't copy-protected. Nothing was recorded.",
  "unknown_player": "This lesson's player can't be checked. Nothing was recorded.",
  "no_capture": "This app can't capture this player's audio. Nothing was recorded.",
  "no_media": "No video found on this page. Nothing was recorded.",
  "not_playing": "Press play on the lesson, then try again. Nothing was recorded."
}/*STOPS-END*/;
window.RAMSEY_STOP_GENERIC = "This lesson can't be transcribed right now. Nothing was recorded.";
window.ramseyStopMessage = reason =>
  (typeof reason === 'string' && Object.prototype.hasOwnProperty.call(window.RAMSEY_STOPS, reason))
    ? window.RAMSEY_STOPS[reason] : window.RAMSEY_STOP_GENERIC;

window.COLLEGEBOARD_STOPS = {
  "drm": "This video is copy-protected and has no captions we can read. Nothing was recorded.",
  "drm_unknown": "We couldn't confirm this video isn't copy-protected. Nothing was recorded.",
  "unknown_player": "This video's player can't be checked. Nothing was recorded.",
  "no_capture": "This app can't capture this player's audio. Nothing was recorded.",
  "no_media": "No video found on this page. Nothing was recorded.",
  "not_playing": "Press play on the video, then try again. Nothing was recorded."
};
window.COLLEGEBOARD_STOP_GENERIC = "This video can't be transcribed right now. Nothing was recorded.";
window.collegeBoardStopMessage = reason =>
  (typeof reason === 'string' && Object.prototype.hasOwnProperty.call(window.COLLEGEBOARD_STOPS, reason))
    ? window.COLLEGEBOARD_STOPS[reason] : window.COLLEGEBOARD_STOP_GENERIC;
