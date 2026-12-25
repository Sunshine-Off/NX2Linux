/* The samples-passed counter of libnx2linux_gpu.so (gpu.c), on whatever Vulkan 1.3 device there is (NX2LINUX_GPU=soft: the CPU one).
 * A game leaves out what a report calls hidden: 0 means that everything was counted and nothing passed, never that the host could not count. */
#define _GNU_SOURCE   /* RTLD_NEXT */
#include "nx2gpu_types.h"

#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>
#include <vulkan/vulkan.h>

int nx2gpu_open(int prefer_software);
const char *nx2gpu_error(void);
const char *nx2gpu_name(void);
uint32_t nx2gpu_shader(const void *spv, uint32_t bytes);
uint32_t nx2gpu_image(uint32_t w, uint32_t h, uint32_t depth, uint32_t layers, uint32_t levels, uint32_t format, int kind);
void nx2gpu_image_free(uint32_t id);
int nx2gpu_clear_color(uint32_t id, const float *rgba, uint32_t level, uint32_t nlevels, uint32_t layer, uint32_t nlayers);
int nx2gpu_draw(const Nx2Draw *d);
int nx2gpu_dispatch(Nx2Dispatch *d);
int nx2gpu_flush(void);
int nx2gpu_samples_reset(void);
int nx2gpu_samples_report(uint64_t tag);
void nx2gpu_samples_lost(void);
void nx2gpu_samples_empty(void);
void nx2gpu_writes_lost(void);
int nx2gpu_samples_run(void);
int nx2gpu_samples_take(uint64_t *out, uint32_t cap);

/* what the replay asks for a program and for a render target (nvnreplay.inc) */
typedef struct { uint32_t module, kind, nvn_stage, ncb, nsb, ntx, nim, pad, cb[32][2], sb[32][4], tx[32][4]; const uint8_t *c1; } StInfo;
typedef struct { int32_t status; uint32_t nst, alpha_known, alpha_module; uint64_t program, epoch; StInfo st[5]; } ProgInfo;
typedef struct { int32_t status; uint32_t id, w, h, depth, kind, layers, pad; } ImgInfo;
void nx2rep_callbacks(int (*)(uint64_t, ProgInfo *), int (*)(uint64_t, uint32_t *), int (*)(uint64_t, ImgInfo *), int (*)(uint64_t, uint64_t, uint64_t, uint32_t, Nx2Tex *));
void nx2rep_begin(void);
void nx2rep_epoch(int which);
int nx2rep_run(const uint8_t *buf, uint32_t len, uint32_t *stop);

static int failures;
#define CHECK(c) do { if (!(c)) { fprintf(stderr, "%s:%d: %s (last error: %s)\n", __FILE__, __LINE__, #c, nx2gpu_error()); failures++; } } while (0)
enum { RGBA8 = 37, SIZE = 8, TRIANGLES = 4, SEEN = 1 << 20, OP_PROGRAM = 7, OP_DRAW = 11, OP_TARGETS = 12 /* nvnrec.c */ };
static uint32_t vs, ps, target;

/* The library's calls to Vulkan come through here (the executable's symbols win). pool_result, submit_result, wait_result, results_result: what the next calls answer instead of the driver.
 * RULE: what Vulkan asks of queries and render passes, which no driver reports: a query that begins in a pass ends in the same one, each query is reset before it begins, and neither a reset nor a barrier
 * is recorded inside a pass. Every query of the library belongs in a pass: one around a pass costs the end of the pass before it and a barrier */
enum { QUERIES = 1024 };   /* SAMPLE_QUERIES of gpu.c */
static VkResult pool_result, submit_result, wait_result, results_result; static VkQueryResultFlags results_flags;
static int submits, passes, barriers, pass_open, query_open, query_pass; static uint32_t query; static uint8_t fresh[QUERIES];
#define RULE(c) do { if (!(c)) { fprintf(stderr, "%s: %s\n", __func__, #c); failures++; } } while (0)
#define NEXT(name) static PFN_##name next; if (!next) { *(void **)&next = dlsym(RTLD_NEXT, #name); if (!next) abort(); }
static PFN_vkCmdBeginRendering begin_rendering; static PFN_vkCmdEndRendering end_rendering;
static void VKAPI_CALL cmd_begin_rendering(VkCommandBuffer cb, const VkRenderingInfo *info) { RULE(!pass_open && !query_open); pass_open = 1; passes++; begin_rendering(cb, info); }
static void VKAPI_CALL cmd_end_rendering(VkCommandBuffer cb) { RULE(pass_open && !query_open); pass_open = 0; end_rendering(cb); }
PFN_vkVoidFunction vkGetDeviceProcAddr(VkDevice dev, const char *name)
{
    NEXT(vkGetDeviceProcAddr)
    PFN_vkVoidFunction f = next(dev, name);
    if (!strcmp(name, "vkCmdBeginRendering")) { begin_rendering = (PFN_vkCmdBeginRendering)f; return (PFN_vkVoidFunction)cmd_begin_rendering; }
    if (!strcmp(name, "vkCmdEndRendering")) { end_rendering = (PFN_vkCmdEndRendering)f; return (PFN_vkVoidFunction)cmd_end_rendering; }
    return f;
}
VkResult vkCreateQueryPool(VkDevice dev, const VkQueryPoolCreateInfo *info, const VkAllocationCallbacks *a, VkQueryPool *out) { NEXT(vkCreateQueryPool) return pool_result ? pool_result : next(dev, info, a, out); }
VkResult vkBeginCommandBuffer(VkCommandBuffer cb, const VkCommandBufferBeginInfo *info) { NEXT(vkBeginCommandBuffer) pass_open = query_open = 0; return next(cb, info); }
VkResult vkEndCommandBuffer(VkCommandBuffer cb) { NEXT(vkEndCommandBuffer) RULE(!pass_open && !query_open); return next(cb); }
void vkCmdBeginQuery(VkCommandBuffer cb, VkQueryPool pool, uint32_t q, VkQueryControlFlags flags)
{
    NEXT(vkCmdBeginQuery)
    RULE(pass_open && !query_open); RULE(q < QUERIES && fresh[q]);
    if (q < QUERIES) fresh[q] = 0;
    query_open = 1; query = q; query_pass = passes; next(cb, pool, q, flags);
}
void vkCmdEndQuery(VkCommandBuffer cb, VkQueryPool pool, uint32_t q) { NEXT(vkCmdEndQuery) RULE(query_open && query == q); RULE(pass_open && query_pass == passes); query_open = 0; next(cb, pool, q); }
void vkCmdResetQueryPool(VkCommandBuffer cb, VkQueryPool pool, uint32_t first, uint32_t n)
{
    NEXT(vkCmdResetQueryPool)
    RULE(!pass_open && !query_open); RULE(first + n <= QUERIES);
    for (uint32_t i = first; i < first + n && i < QUERIES; i++) fresh[i] = 1;
    next(cb, pool, first, n);
}
void vkCmdPipelineBarrier2(VkCommandBuffer cb, const VkDependencyInfo *d) { NEXT(vkCmdPipelineBarrier2) RULE(!pass_open); barriers++; next(cb, d); }
VkResult vkQueueSubmit2(VkQueue queue, uint32_t n, const VkSubmitInfo2 *s, VkFence fence) { NEXT(vkQueueSubmit2) if (submit_result) return submit_result; submits++; return next(queue, n, s, fence); }
VkResult vkWaitForFences(VkDevice dev, uint32_t n, const VkFence *f, VkBool32 all, uint64_t ns) { NEXT(vkWaitForFences) VkResult r = next(dev, n, f, all, ns); return wait_result ? wait_result : r; }
VkResult vkGetQueryPoolResults(VkDevice dev, VkQueryPool pool, uint32_t first, uint32_t n, size_t bytes, void *out, VkDeviceSize stride, VkQueryResultFlags flags)
{
    NEXT(vkGetQueryPoolResults)
    results_flags |= flags;
    return results_result ? results_result : next(dev, pool, first, n, bytes, out, stride, flags);
}

static uint32_t shader(const char *path)
{
    static uint32_t words[16384];
    FILE *f = fopen(path, "rb"); if (!f) { fprintf(stderr, "cannot read %s\n", path); return 0; }
    size_t n = fread(words, 1, sizeof words, f); fclose(f);
    return nx2gpu_shader(words, (uint32_t)n);
}

/* a draw over the first `samples` pixels (whole rows) of an image: the middle of the triangle of shaders/triangle.vert, much enlarged */
static int cover(uint32_t image, int samples)
{
    Nx2Draw d; memset(&d, 0, sizeof d);
    d.vs = vs; d.ps = ps; d.ntargets = 1; d.targets[0].image = image; d.blend[0].mask = 15;
    d.topology = TRIANGLES; d.count = 3; d.instances = 1;
    d.viewport[0] = d.viewport[1] = -400; d.viewport[2] = d.viewport[3] = 800; d.depth_range[1] = 1; d.scissor[2] = SIZE; d.scissor[3] = samples / SIZE;
    return nx2gpu_draw(&d);
}

/* the answer of the one report that is there, which must have this tag. UINT64_MAX: something else is there */
static uint64_t answer(uint64_t tag)
{
    uint64_t out[4];
    return nx2gpu_samples_take(out, 2) == 1 && out[0] == tag ? out[1] : UINT64_MAX;
}

static void a_game_that_never_resets(void)
{
    CHECK(cover(target, 64) == 0); CHECK(nx2gpu_samples_report(1) == 0); CHECK(nx2gpu_samples_run() == 1);
    uint64_t before = answer(1);
    CHECK(cover(target, 16) == 0); CHECK(nx2gpu_samples_report(2) == 0); CHECK(nx2gpu_samples_run() == 1);
    CHECK(answer(2) - before == 16);        /* it takes the difference of two reports */
}

static void what_ends_a_submission_does_not_end_the_count(void)
{
    static const float RED[4] = { 1, 0, 0, 1 };
    uint32_t other = nx2gpu_image(SIZE, SIZE, 1, 1, 1, RGBA8, 0), spare = nx2gpu_image(SIZE, SIZE, 1, 1, 1, RGBA8, 0);
    CHECK(nx2gpu_samples_reset() == 0);
    CHECK(cover(target, 8) == 0); CHECK(cover(other, 16) == 0);      /* two passes, one query */
    CHECK(nx2gpu_clear_color(other, RED, 0, 0, 0, 0) == 0);          /* closes the pass */
    CHECK(cover(other, 8) == 0);
    nx2gpu_image_free(spare);                                        /* runs what was recorded */
    CHECK(cover(target, 32) == 0); CHECK(nx2gpu_flush() == 0);
    CHECK(nx2gpu_flush() == 0);                                      /* with nothing recorded */
    int before = submits;
    CHECK(nx2gpu_samples_report(3) == 0);
    CHECK(nx2gpu_samples_run() == 0); CHECK(submits == before);      /* everything before the report has run: nothing to wait for */
    CHECK(answer(3) == 64);
    CHECK(nx2gpu_samples_reset() == 0); CHECK(nx2gpu_samples_report(4) == 0); CHECK(nx2gpu_samples_run() == 0);
    CHECK(answer(4) == 0);                                           /* nothing was drawn, and that is known */
    nx2gpu_image_free(other);
    CHECK(!(results_flags & VK_QUERY_RESULT_WAIT_BIT));              /* the fence was waited for, the results are there */
}

/* A reset and a report around each draw, as many games do: the pass of the draws stays open, also when there are more of them than queries */
static void queries_share_the_pass_of_their_draws(void)
{
    enum { DRAWS = QUERIES + 100 };
    static uint64_t out[2 * DRAWS];
    CHECK(nx2gpu_flush() == 0);
    int p = passes, b = barriers, s = submits, wrong = 0;
    for (int i = 0; i < DRAWS; i++) {
        CHECK(nx2gpu_samples_reset() == 0); CHECK(cover(target, 8 * (1 + i % 8)) == 0); CHECK(nx2gpu_samples_report(1000 + i) == 0);
        if (i == QUERIES - 1) CHECK(passes == p + 1 && barriers == b && submits == s);
    }
    CHECK(nx2gpu_samples_run() == 1); CHECK(passes == p + 2 && submits == s + 2);
    CHECK(nx2gpu_samples_take(out, DRAWS) == DRAWS);
    for (int i = 0; i < DRAWS; i++) wrong += out[2 * i] != (uint64_t)(1000 + i) || out[2 * i + 1] != (uint64_t)(8 * (1 + i % 8));
    CHECK(!wrong);
    uint32_t other = nx2gpu_image(SIZE, SIZE, 1, 1, 1, RGBA8, 0);
    for (int i = 0; i < QUERIES; i++) { CHECK(nx2gpu_samples_reset() == 0); CHECK(cover(target, 8) == 0); }
    CHECK(cover(other, 32) == 0); CHECK(nx2gpu_samples_report(40) == 0);   /* another pass while the last query is open */
    CHECK(nx2gpu_samples_run() == 1); CHECK(answer(40) == 40);
    nx2gpu_image_free(other);
}

static void a_draw_the_host_leaves_out(void)
{
    uint32_t gone = nx2gpu_image(SIZE, SIZE, 1, 1, 1, RGBA8, 0);
    nx2gpu_image_free(gone);
    CHECK(nx2gpu_samples_reset() == 0);
    CHECK(cover(gone, 64) == 1); CHECK(nx2gpu_samples_report(5) == 0);
    CHECK(nx2gpu_samples_run() == 0); CHECK(answer(5) == SEEN);
    CHECK(nx2gpu_samples_reset() == 0);
    CHECK(cover(target, 8) == 0); for (int i = 0; i < 5000; i++) CHECK(cover(gone, 64) == 1);
    nx2gpu_samples_lost(); CHECK(cover(target, 8) == 0); CHECK(nx2gpu_samples_report(6) == 0);
    CHECK(nx2gpu_samples_run() == 1); CHECK(answer(6) == SEEN + 16);   /* once for all of them: the low 32 bits, which some games read, cannot come to 0 */
    CHECK(nx2gpu_samples_reset() == 0); CHECK(cover(target, 8) == 0); CHECK(nx2gpu_samples_report(7) == 0);
    CHECK(nx2gpu_samples_run() == 1); CHECK(answer(7) == 8);           /* the next count knows nothing of it */
}

/* the draws that never reach nx2gpu_draw: the replay leaves them out itself */
static int program_cb(uint64_t program, ProgInfo *out)
{
    (void)program;
    out->nst = 2; out->st[0].module = vs; out->st[1].module = ps; out->st[1].kind = out->st[1].nvn_stage = 1;
    return 0;
}
static int refused; /* the render target has no image */
static int target_cb(uint64_t ptr, ImgInfo *out) { (void)ptr; out->id = target; out->w = out->h = SIZE; out->layers = 1; return refused; }

static uint64_t replayed(uint64_t tag, uint64_t vertices)
{
    const uint64_t rec[] = { OP_PROGRAM | 3ull << 32, 0x1000, 0x1F,
                             OP_TARGETS | 10ull << 32, 1, 0, 0, 0, 0, 0x2000, 0, 0, 0,
                             OP_DRAW | 10ull << 32, 0, TRIANGLES, 0, vertices, 0, 0, 0, 0, 1 };
    uint32_t stop = 0;
    CHECK(nx2gpu_samples_reset() == 0);
    nx2rep_begin(); nx2rep_epoch(2);
    CHECK(nx2rep_run((const uint8_t *)rec, sizeof rec, &stop) == 0);
    CHECK(nx2gpu_samples_report(tag) == 0); CHECK(nx2gpu_samples_run() >= 0);
    return answer(tag);
}

static void a_draw_the_replay_leaves_out(void)
{
    nx2rep_callbacks(program_cb, NULL, target_cb, NULL);
    uint64_t n = replayed(20, 3);
    CHECK(n > 0 && n < SIZE * SIZE);
    CHECK(replayed(21, 0) == 0);     /* the game's own empty draw: nothing passed, and that is known */
    refused = 1; CHECK(replayed(22, 3) == SEEN);
    refused = 0; CHECK(replayed(23, 3) == n);
}

static void a_submission_the_driver_refuses(void)
{
    CHECK(nx2gpu_samples_reset() == 0); CHECK(cover(target, 64) == 0); CHECK(nx2gpu_samples_report(8) == 0);
    submit_result = VK_ERROR_OUT_OF_DEVICE_MEMORY;
    CHECK(nx2gpu_samples_run() == -1 && strstr(nx2gpu_error(), "vkQueueSubmit2"));
    submit_result = VK_SUCCESS;
    CHECK(answer(8) == SEEN);
    for (int i = 0; i < 2; i++) {   /* the counter goes on, from its first query */
        CHECK(nx2gpu_samples_reset() == 0); CHECK(cover(target, 16) == 0); CHECK(nx2gpu_samples_report(9) == 0);
        CHECK(nx2gpu_samples_run() == 1); CHECK(answer(9) == 16);
    }
    CHECK(nx2gpu_samples_reset() == 0); CHECK(cover(target, 64) == 0); CHECK(nx2gpu_samples_report(10) == 0);
    results_result = VK_NOT_READY;
    CHECK(nx2gpu_samples_run() == 1);
    results_result = VK_SUCCESS;
    CHECK(answer(10) == SEEN);
}

static void a_counter_there_is_no_pool_for(void)
{
    pool_result = VK_ERROR_OUT_OF_DEVICE_MEMORY;
    CHECK(cover(target, 64) == 0);
    CHECK(nx2gpu_samples_reset() == -1); CHECK(cover(target, 64) == 0);
    CHECK(nx2gpu_samples_report(11) == -1 && strstr(nx2gpu_error(), "vkCreateQueryPool"));
    CHECK(nx2gpu_samples_run() == 0); CHECK(answer(11) == SEEN);
    CHECK(nx2gpu_samples_reset() == -1); CHECK(cover(target, 64) == 0);
    pool_result = VK_SUCCESS;
    CHECK(nx2gpu_samples_report(12) == 0); CHECK(answer(12) == SEEN);   /* there is one now, but the draw came before it */
}

/* An indirect draw whose record in memory is empty: nothing passed, and that is known as long as everything that could have written the record has run. Each cause is for the rest of a run: in a process of its own */
enum { NOTHING, A_DISPATCH_PYTHON_LEFT_OUT, A_DRAW_PYTHON_LEFT_OUT, A_DRAW, A_DISPATCH, A_SUBMISSION, CAUSES };
static int an_empty_record_after(int cause)
{
    CHECK(nx2gpu_samples_reset() == 0); CHECK(cover(target, 8) == 0);
    switch (cause) {
    case A_DISPATCH_PYTHON_LEFT_OUT: nx2gpu_writes_lost(); break;
    case A_DRAW_PYTHON_LEFT_OUT: nx2gpu_samples_lost(); break;
    case A_DRAW: CHECK(cover(0xFFFF, 64) == 1); break;
    case A_DISPATCH: { Nx2Dispatch d; memset(&d, 0, sizeof d); CHECK(nx2gpu_dispatch(&d) == -1); break; }
    case A_SUBMISSION: submit_result = VK_ERROR_OUT_OF_DEVICE_MEMORY; CHECK(nx2gpu_flush() == -1); submit_result = VK_SUCCESS;
    }
    CHECK(nx2gpu_samples_reset() == 0); CHECK(cover(target, 16) == 0); nx2gpu_samples_empty(); CHECK(nx2gpu_samples_report(30) == 0);
    CHECK(nx2gpu_samples_run() == 1); CHECK(answer(30) == (cause == NOTHING ? 16 : SEEN + 16));
    return failures;
}

static void a_gpu_that_hangs(void)
{
    CHECK(nx2gpu_samples_reset() == 0); CHECK(cover(target, 64) == 0); CHECK(nx2gpu_samples_report(13) == 0);
    wait_result = VK_TIMEOUT;
    CHECK(nx2gpu_samples_run() == -1);
    CHECK(answer(13) == SEEN);
    CHECK(nx2gpu_samples_reset() == -1); CHECK(cover(target, 64) == -1); CHECK(nx2gpu_samples_report(14) == -1);   /* the device is dropped */
    CHECK(nx2gpu_samples_run() == 0); CHECK(answer(14) == SEEN);
}

static int start(void)
{
    const char *want = getenv("NX2LINUX_GPU");
    if (nx2gpu_open(want && !strcmp(want, "soft"))) { fprintf(stderr, "SKIP: no Vulkan 1.3 device: %s\n", nx2gpu_error()); return 77; }
    vs = shader(NX2LINUX_SHADER_DIR "/triangle.vert.spv"); ps = shader(NX2LINUX_SHADER_DIR "/triangle.frag.spv"); target = nx2gpu_image(SIZE, SIZE, 1, 1, 1, RGBA8, 0);
    CHECK(vs && ps && target);
    return 0;
}

int main(void)
{
    for (int cause = 0; cause < CAUSES; cause++) {   /* before this process opens the device */
        pid_t pid = fork(); int status = 0;
        if (!pid) { int r = start(); fflush(stderr); _exit(r ? r : an_empty_record_after(cause) != 0); }
        CHECK(pid > 0 && waitpid(pid, &status, 0) == pid);
        if (WIFEXITED(status) && WEXITSTATUS(status) == 77) return 77;
        if (!WIFEXITED(status) || WEXITSTATUS(status)) { fprintf(stderr, "an empty record after cause %d: status %#x\n", cause, status); failures++; }
    }
    if (start()) return 77;
    a_counter_there_is_no_pool_for();
    a_game_that_never_resets();
    what_ends_a_submission_does_not_end_the_count();
    queries_share_the_pass_of_their_draws();
    a_draw_the_host_leaves_out();
    a_draw_the_replay_leaves_out();
    a_submission_the_driver_refuses();
    CHECK(submits > 0);
    a_gpu_that_hangs();   /* the last one: it drops the device */
    if (failures) { fprintf(stderr, "%d failures on %s\n", failures, nx2gpu_name()); return 1; }
    printf("gpu samples: ok on %s\n", nx2gpu_name());
    return 0;
}
