#include "pulse.h"
#include <stdio.h>
#include <stdlib.h>

extern int target_capture(const char *binary, const char *pid, const char *app,
                          const char *node, const char *media);

static void track(pulse_audio *a, pa_operation *op) {
    if (op) {
        a->pending++;
        pa_operation_unref(op);
    } else {
        a->failed = 1;
    }
}

static void mute_done(pa_context *ctx, int success, void *data) {
    pulse_audio *a = data;
    a->pending--;
    if (!success && pa_context_errno(ctx) != PA_ERR_NOENTITY) {
        fprintf(stderr, "Could not update capture mute: %s\n", pulse_error(a));
        a->failed = 1;
    }
}

static void source_info(pa_context *ctx, const pa_source_output_info *info, int end, void *data) {
    pulse_audio *a = data;
    if (end) {
        a->pending--;
        if (end < 0 && pa_context_errno(ctx) != PA_ERR_NOENTITY) a->failed = 1;
        return;
    }
    if (!info || !info->proplist || !target_capture(
            pa_proplist_gets(info->proplist, PA_PROP_APPLICATION_PROCESS_BINARY),
            pa_proplist_gets(info->proplist, PA_PROP_APPLICATION_PROCESS_ID),
            pa_proplist_gets(info->proplist, PA_PROP_APPLICATION_NAME),
            pa_proplist_gets(info->proplist, "node.name"),
            pa_proplist_gets(info->proplist, PA_PROP_MEDIA_NAME))) return;
    if (!a->control) {
        fprintf(stderr, "Found target capture stream %u (muted=%s)\n", info->index, info->mute ? "yes" : "no");
    } else if (!!info->mute != a->muted) {
        track(a, pa_context_set_source_output_mute(ctx, info->index, a->muted, mute_done, a));
    }
}

static void source_event(pa_context *ctx, pa_subscription_event_type_t event, uint32_t index, void *data) {
    pulse_audio *a = data;
    if ((event & PA_SUBSCRIPTION_EVENT_FACILITY_MASK) == PA_SUBSCRIPTION_EVENT_SOURCE_OUTPUT &&
        (event & PA_SUBSCRIPTION_EVENT_TYPE_MASK) != PA_SUBSCRIPTION_EVENT_REMOVE) {
        track(a, pa_context_get_source_output_info(ctx, index, source_info, a));
    }
}

static void subscribed(pa_context *ctx, int success, void *data) {
    (void)ctx;
    pulse_audio *a = data;
    a->pending--;
    if (!success) a->failed = 1;
}

pulse_audio *pulse_open(int control) {
    pulse_audio *a = calloc(1, sizeof *a);
    if (!a) return NULL;
    a->control = control;
    a->muted = 1;
    a->loop = pa_mainloop_new();
    if (a->loop) a->context = pa_context_new(pa_mainloop_get_api(a->loop), "Microphone push-to-talk");
    if (!a->context || pa_context_connect(a->context, NULL, 0, NULL) < 0) {
        pulse_close(a);
        return NULL;
    }
    return a;
}

const char *pulse_error(pulse_audio *a) {
    return pa_strerror(pa_context_errno(a->context));
}

int pulse_pump(pulse_audio *a) {
    for (int i = 0; i < 32; ++i) {
        int count = pa_mainloop_iterate(a->loop, 0, NULL);
        if (count < 0) return -1;
        if (!count) break;
    }
    return a->failed || !PA_CONTEXT_IS_GOOD(pa_context_get_state(a->context)) ? -1 : 0;
}

void pulse_listen(pulse_audio *a) {
    pa_context_set_subscribe_callback(a->context, source_event, a);
    track(a, pa_context_subscribe(a->context, PA_SUBSCRIPTION_MASK_SOURCE_OUTPUT, subscribed, a));
    pulse_mute(a, 1);
}

void pulse_mute(pulse_audio *a, int muted) {
    a->muted = muted;
    track(a, pa_context_get_source_output_info_list(a->context, source_info, a));
}

static const char cue_name[] = "mic-ptt-release";

int pulse_cue_upload(pulse_audio *a, unsigned rate, unsigned channels, size_t size) {
    pa_sample_spec spec = {PA_SAMPLE_S16LE, rate, channels};
    if (!pa_sample_spec_valid(&spec)) return -1;
    a->cue = pa_stream_new(a->context, cue_name, &spec, NULL);
    if (!a->cue) return -1;
    if (pa_stream_connect_upload(a->cue, size) < 0) {
        pulse_cue_close(a);
        return -1;
    }
    return 0;
}

static void cue_played(pa_context *ctx, int success, void *data) {
    (void)ctx;
    if (!success) fprintf(stderr, "Could not play release cue: %s\n", pulse_error(data));
}

void pulse_cue_play(pulse_audio *a) {
    pa_operation *op = pa_context_play_sample(a->context, cue_name, NULL, 49152, cue_played, a);
    if (op) pa_operation_unref(op);
    else cue_played(a->context, 0, a);
}

static void cue_removed(pa_context *ctx, int success, void *data) {
    (void)ctx;
    (void)success;
    ((pulse_audio *)data)->pending--;
}

void pulse_cue_remove(pulse_audio *a) {
    pa_operation *op = pa_context_remove_sample(a->context, cue_name, cue_removed, a);
    if (op) track(a, op);
}

void pulse_cue_close(pulse_audio *a) {
    if (!a->cue) return;
    pa_stream_disconnect(a->cue);
    pa_stream_unref(a->cue);
    a->cue = NULL;
}

void pulse_close(pulse_audio *a) {
    pulse_cue_close(a);
    if (a->context) {
        pa_context_disconnect(a->context);
        pa_context_unref(a->context);
    }
    if (a->loop) pa_mainloop_free(a->loop);
    free(a);
}
