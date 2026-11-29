#include <pulse/pulseaudio.h>

typedef struct pulse_audio {
    pa_mainloop *loop;
    pa_context *context;
    pa_stream *cue;
    int control, muted, pending, failed;
} pulse_audio;

pulse_audio *pulse_open(int control);
const char *pulse_error(pulse_audio *a);
int pulse_pump(pulse_audio *a);
void pulse_listen(pulse_audio *a);
void pulse_mute(pulse_audio *a, int muted);
int pulse_cue_upload(pulse_audio *a, unsigned rate, unsigned channels, size_t size);
void pulse_cue_play(pulse_audio *a);
void pulse_cue_remove(pulse_audio *a);
void pulse_cue_close(pulse_audio *a);
void pulse_close(pulse_audio *a);
