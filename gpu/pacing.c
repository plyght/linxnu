#include <limits.h>
#include <stdio.h>
#include <stdlib.h>

enum { HISTORY = 512 };

struct lx_pacing {
    unsigned long long ticks, links[HISTORY], callbacks[HISTORY], handoffs[HISTORY];
    unsigned long long encoded[HISTORY], completed[HISTORY], gpu[HISTORY];
};

struct lx_intervals {
    unsigned count;
    unsigned long long samples[HISTORY];
};

struct lx_pacing_report {
    unsigned changed, held, unknown;
    struct lx_intervals display, callbacks, linux_frames, latency;
    struct lx_intervals encoding, completion, gpu;
};

static int compare_time(const void *left, const void *right) {
    unsigned long long a = *(const unsigned long long *)left, b = *(const unsigned long long *)right;
    return (a>b)-(a<b);
}

static unsigned long long lx_microseconds(double t) {
    return t > 0 && t < (double)ULLONG_MAX/1e6 ? (unsigned long long)(t*1e6+0.5) : 0;
}

static unsigned long long lx_begin(unsigned long long count) {
    return count > HISTORY ? count-HISTORY : 0;
}

static struct lx_intervals lx_presentations(const unsigned long long *times, unsigned long long count, unsigned first) {
    struct lx_intervals gaps = {0};
    unsigned long long previous = 0;
    for (unsigned long long i = lx_begin(count); i < count; ++i) {
        if (i+1 < first) continue;
        unsigned long long t = times[i%HISTORY];
        if (t == ULLONG_MAX) t = 0;
        if (previous && t > previous) gaps.samples[gaps.count++] = t-previous;
        previous = t;
    }
    return gaps;
}

static void lx_summary_line(FILE *log, const char *name, struct lx_intervals *series) {
    unsigned n = series->count;
    unsigned long long *s = series->samples;
    if (!n) {
        fprintf(log,"%s unavailable. No usable timestamp pairs.\n",name);
        return;
    }
    qsort(s,n,sizeof *s,compare_time);
    fprintf(log,"%s, %u samples, median %.3f ms, 95th percentile %.3f ms.\n",
            name,n,s[(n-1)/2]/1000.0,s[(95*n-1)/100]/1000.0);
}

static unsigned long long lx_visible(const struct lx_pacing *p, const unsigned long long *shown,
                                     unsigned long long count, unsigned long long tick) {
    unsigned long long id = 0, last = 0;
    for (unsigned long long i = lx_begin(count); i < count; ++i) {
        unsigned long long ready = p->handoffs[i%HISTORY], t = shown[i%HISTORY];
        if (!t || ready > tick) continue;
        if (!ready || t == ULLONG_MAX || t < ready) {
            id = 0;
        } else if (t <= tick) {
            id = t > last ? i+1 : 0;
            if (t > last) last = t;
        }
    }
    return id;
}

static void lx_pacing_measure(const struct lx_pacing *p, const unsigned long long *shown,
                             unsigned long long count, struct lx_pacing_report *r) {
    *r = (struct lx_pacing_report){0};
    unsigned long long previous = 0;
    for (unsigned long long i = lx_begin(count); i < count; ++i) {
        unsigned long long ready = p->handoffs[i%HISTORY], t = shown[i%HISTORY];
        if (previous && ready > previous)
            r->linux_frames.samples[r->linux_frames.count++] = ready-previous;
        if (ready && t != ULLONG_MAX && t >= ready)
            r->latency.samples[r->latency.count++] = t-ready;
        unsigned long long encoded = p->encoded[i%HISTORY], done = p->completed[i%HISTORY];
        if (ready && encoded >= ready) {
            r->encoding.samples[r->encoding.count++] = encoded-ready;
            if (done >= encoded) {
                r->completion.samples[r->completion.count++] = done-ready;
                if (p->gpu[i%HISTORY]) r->gpu.samples[r->gpu.count++] = p->gpu[i%HISTORY];
            }
        }
        previous = ready;
    }
    previous = 0;
    unsigned long long prior_id = 0, latest = 0, previous_callback = 0;
    for (unsigned long long i = lx_begin(p->ticks); i < p->ticks; ++i) {
        unsigned long long callback = p->callbacks[i%HISTORY];
        if (previous_callback && callback > previous_callback)
            r->callbacks.samples[r->callbacks.count++] = callback-previous_callback;
        previous_callback = callback;
        unsigned long long tick = p->links[i%HISTORY];
        if (tick <= latest) {
            ++r->unknown;
            previous = prior_id = 0;
            continue;
        }
        latest = tick;
        unsigned long long id = lx_visible(p,shown,count,tick);
        if (previous) {
            r->display.samples[r->display.count++] = tick-previous;
            if (!prior_id || !id || id < prior_id) ++r->unknown;
            else if (id == prior_id) ++r->held;
            else ++r->changed;
        } else ++r->unknown;
        previous = tick;
        prior_id = id;
    }
}

static void lx_distribution(FILE *log, const char *name, struct lx_intervals *series) {
    unsigned n = series->count;
    unsigned long long *s = series->samples;
    fprintf(log,"Pacing %s %u samples",name,n);
    if (n) {
        qsort(s,n,sizeof *s,compare_time);
        fprintf(log,", p50 %llu us, p95 %llu us, p99 %llu us, longest %llu us",
                s[(n-1)/2],s[(95*n-1)/100],s[(99*n-1)/100],s[n-1]);
    }
    fputc('\n',log);
}

static void lx_pacing_print(FILE *log, const struct lx_pacing *p, const unsigned long long *shown,
                            unsigned long long count) {
    struct lx_pacing_report r;
    lx_pacing_measure(p,shown,count,&r);
    fprintf(log,"Pacing display links %llu, sampled %u, changed %u, held %u, unknown %u\n",
            p->ticks,r.changed+r.held+r.unknown,r.changed,r.held,r.unknown);
    lx_distribution(log,"link intervals",&r.display);
    lx_distribution(log,"callback intervals",&r.callbacks);
    lx_distribution(log,"Linux handoff intervals",&r.linux_frames);
    lx_distribution(log,"handoff to encoding",&r.encoding);
    lx_distribution(log,"handoff to command completion",&r.completion);
    lx_distribution(log,"Metal GPU duration",&r.gpu);
    lx_distribution(log,"handoff to presentation",&r.latency);
}
