/* The image table of libnx2linux_gpu.so (gpu.c) and the replay that keeps image ids (nvnreplay.inc), on whatever Vulkan 1.3 device there is (NX2LINUX_GPU=soft: the CPU one).
 * The slot of a freed image is used again, so a run may create any number of images, and the id of a freed image never reaches the image that lives in its slot now. */
#define _GNU_SOURCE   /* RTLD_NEXT */
#include "nx2gpu_types.h"

#include <dlfcn.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vulkan/vulkan.h>

int nx2gpu_abi(void);
int nx2gpu_open(int prefer_software);
const char *nx2gpu_error(void);
const char *nx2gpu_name(void);
uint32_t nx2gpu_shader(const void *spv, uint32_t bytes);
uint32_t nx2gpu_image(uint32_t w, uint32_t h, uint32_t depth, uint32_t layers, uint32_t levels, uint32_t format, int kind);
uint32_t nx2gpu_image_limit(uint32_t n);
void nx2gpu_image_free(uint32_t id);
int nx2gpu_upload(uint32_t id, const void *pixels, uint64_t bytes, uint32_t level, uint32_t layer, uint32_t x, uint32_t y, uint32_t z, uint32_t w, uint32_t h, uint32_t d);
int nx2gpu_copy_image(uint32_t src, uint32_t dst, uint32_t slevel, uint32_t slayer, uint32_t dlevel, uint32_t dlayer, const int32_t *so, const int32_t *dof, const uint32_t *ext);
int nx2gpu_read(uint32_t id, void *out, uint64_t bytes);
int nx2gpu_read_region(uint32_t id, void *out, uint64_t bytes, uint32_t level, uint32_t layer, int32_t x, int32_t y, int32_t z, uint32_t w, uint32_t h, uint32_t d);
int nx2gpu_clear_color(uint32_t id, const float *rgba, uint32_t level, uint32_t nlevels, uint32_t layer, uint32_t nlayers);
int nx2gpu_clear_depth(uint32_t id, float depth, uint32_t stencil);
int nx2gpu_draw(const Nx2Draw *d);
int nx2gpu_dispatch(Nx2Dispatch *d);
int nx2gpu_present(uint32_t id);
uint32_t nx2gpu_samplers(void);
int nx2gpu_logic_ops(void);
void nx2gpu_stats(uint64_t *out);

/* what the replay asks for a program and for a render target (nvnreplay.inc) */
typedef struct { uint32_t module, kind, nvn_stage, ncb, nsb, ntx, nim, pad, cb[32][2], sb[32][4], tx[32][4]; const uint8_t *c1; } StInfo;
typedef struct { int32_t status; uint32_t nst, alpha_known, alpha_module; uint64_t program, epoch; StInfo st[5]; } ProgInfo;
typedef struct { int32_t status; uint32_t id, w, h, depth, kind, layers, pad; } ImgInfo;
void nx2rep_callbacks(int (*)(uint64_t, ProgInfo *), int (*)(uint64_t, uint32_t *), int (*)(uint64_t, ImgInfo *), int (*)(uint64_t, uint64_t, uint64_t, uint32_t, Nx2Tex *));
void nx2rep_begin(void);
void nx2rep_epoch(int which);
int nx2rep_run(const uint8_t *buf, uint32_t len, uint32_t *stop);
void nx2rep_stats(uint64_t *out);

static int failures;
#define CHECK(c) do { if (!(c)) { fprintf(stderr, "%s:%d: %s (last error: %s)\n", __FILE__, __LINE__, #c, nx2gpu_error()); failures++; } } while (0)
enum { RGBA8 = 37, D32 = 126, BC1 = 133, SIZE = 8, BYTES = SIZE * SIZE * 4, TRIANGLES = 4 };
static const float RED[4] = { 1, 0, 0, 1 }, GREEN[4] = { 0, 1, 0, 1 }, BLUE[4] = { 0, 0, 1, 1 };
static uint32_t vs, ps, ps_sampled;

/* The library's calls to Vulkan come through here (the executable's symbols win): what it makes and gives back is counted, and a full card is a switch. memory_result, bind_result: what the next calls answer instead of the driver. uploaded: the size of the last copy from a buffer */
static int images_made, memories_made, views_made; static VkResult memory_result, bind_result; static VkExtent3D uploaded;
#define NEXT(name) static PFN_##name next; if (!next) { *(void **)&next = dlsym(RTLD_NEXT, #name); if (!next) abort(); }
VkResult vkCreateImage(VkDevice dev, const VkImageCreateInfo *info, const VkAllocationCallbacks *a, VkImage *out) { NEXT(vkCreateImage) VkResult r = next(dev, info, a, out); images_made += r == VK_SUCCESS; return r; }
void vkDestroyImage(VkDevice dev, VkImage image, const VkAllocationCallbacks *a) { NEXT(vkDestroyImage) images_made -= image != VK_NULL_HANDLE; next(dev, image, a); }
VkResult vkAllocateMemory(VkDevice dev, const VkMemoryAllocateInfo *info, const VkAllocationCallbacks *a, VkDeviceMemory *out)
{
    NEXT(vkAllocateMemory)
    VkResult r = memory_result ? memory_result : next(dev, info, a, out);
    memories_made += r == VK_SUCCESS; return r;
}
void vkFreeMemory(VkDevice dev, VkDeviceMemory memory, const VkAllocationCallbacks *a) { NEXT(vkFreeMemory) memories_made -= memory != VK_NULL_HANDLE; next(dev, memory, a); }
VkResult vkBindImageMemory(VkDevice dev, VkImage image, VkDeviceMemory memory, VkDeviceSize offset) { NEXT(vkBindImageMemory) return bind_result ? bind_result : next(dev, image, memory, offset); }
void vkGetPhysicalDeviceFeatures(VkPhysicalDevice phys, VkPhysicalDeviceFeatures *f) { NEXT(vkGetPhysicalDeviceFeatures) next(phys, f); f->logicOp = VK_FALSE; }   /* a device without logic operations (test_horizon_gpu.py has them) */
VkResult vkCreateImageView(VkDevice dev, const VkImageViewCreateInfo *info, const VkAllocationCallbacks *a, VkImageView *out) { NEXT(vkCreateImageView) VkResult r = next(dev, info, a, out); views_made += r == VK_SUCCESS; return r; }
void vkDestroyImageView(VkDevice dev, VkImageView view, const VkAllocationCallbacks *a) { NEXT(vkDestroyImageView) views_made -= view != VK_NULL_HANDLE; next(dev, view, a); }
void vkCmdCopyBufferToImage(VkCommandBuffer cb, VkBuffer from, VkImage to, VkImageLayout layout, uint32_t n, const VkBufferImageCopy *regions) { NEXT(vkCmdCopyBufferToImage) uploaded = regions[0].imageExtent; next(cb, from, to, layout, n, regions); }

static uint32_t image(void) { return nx2gpu_image(SIZE, SIZE, 1, 1, 1, RGBA8, 0); }

static uint32_t filled(const float *rgba)
{
    uint32_t id = image();
    CHECK(id && nx2gpu_clear_color(id, rgba, 0, 0, 0, 0) == 0);
    return id;
}

/* every pixel of the image is this colour (each component 0 or 1) */
static int is(uint32_t id, const float *rgba)
{
    uint8_t px[BYTES];
    if (nx2gpu_read(id, px, BYTES)) return 0;
    for (int i = 0; i < BYTES; i++) if (px[i] != (uint8_t)(rgba[i % 4] * 255)) return 0;
    return 1;
}

static uint32_t shader(const char *path)
{
    static uint32_t words[16384];
    FILE *f = fopen(path, "rb"); if (!f) { fprintf(stderr, "cannot read %s\n", path); return 0; }
    size_t n = fread(words, 1, sizeof words, f); fclose(f);
    return nx2gpu_shader(words, (uint32_t)n);
}

/* the triangle of shaders/triangle.vert: it covers the centre of the target, not its corners */
static Nx2Draw draw_into(uint32_t target)
{
    Nx2Draw d; memset(&d, 0, sizeof d);
    d.vs = vs; d.ps = ps; d.ntargets = 1; d.targets[0].image = target; d.blend[0].mask = 15;
    d.topology = TRIANGLES; d.count = 3; d.instances = 1;
    d.viewport[2] = d.viewport[3] = SIZE; d.depth_range[1] = 1; d.scissor[2] = d.scissor[3] = SIZE;
    return d;
}

static Nx2Draw draw_sampling(uint32_t target, uint32_t texture)
{
    Nx2Draw d = draw_into(target);
    d.ps = ps_sampled; d.ntex = 1; d.tex[0].binding = 160; d.tex[0].image = texture; d.tex[0].view_type = 1;
    return d;
}

static int centre_is(uint32_t id, const float *rgba)
{
    uint8_t px[BYTES]; const uint8_t *c = px + (SIZE / 2 * SIZE + SIZE / 2) * 4;
    if (nx2gpu_read(id, px, BYTES)) return 0;
    for (int i = 0; i < 4; i++) if (c[i] != (uint8_t)(rgba[i] * 255)) return 0;
    return 1;
}

static int by_value(const void *a, const void *b) { uint32_t x = *(const uint32_t *)a, y = *(const uint32_t *)b; return x < y ? -1 : x > y; }

/* More images than the table has slots, one at a time: they all go through one slot until its ids are used up, then through another. The last one works, no id came twice, and the first ones still find nothing */
static void more_images_than_slots(void)
{
    enum { PER_SLOT = 1 << 16, TOTAL = PER_SLOT + 200 };
    uint32_t keep = filled(GREEN), *ids = calloc(TOTAL, sizeof *ids), n;
    if (!ids) abort();
    for (n = 0; n < TOTAL; n++) {
        if (!(ids[n] = nx2gpu_image(1, 1, 1, 1, 1, RGBA8, 0))) { fprintf(stderr, "image %u of %u refused: '%s'\n", n + 1, TOTAL, nx2gpu_error()); failures++; free(ids); return; }
        if (n < TOTAL - 1) nx2gpu_image_free(ids[n]);
    }
    CHECK((ids[0] & 0xFFFF) == (ids[1000] & 0xFFFF) && (ids[0] & 0xFFFF) != (ids[TOTAL - 1] & 0xFFFF));
    CHECK(nx2gpu_clear_color(ids[0], RED, 0, 0, 0, 0) == -1);
    uint32_t last = image(); uint8_t in[BYTES], out[BYTES];
    for (int i = 0; i < BYTES; i++) in[i] = (uint8_t)(i * 7);
    CHECK(last && nx2gpu_upload(last, in, BYTES, 0, 0, 0, 0, 0, SIZE, SIZE, 1) == 0 && nx2gpu_read(last, out, BYTES) == 0 && !memcmp(in, out, BYTES));
    CHECK(is(keep, GREEN));   /* the one that lived through all of it */
    nx2gpu_image_free(keep); nx2gpu_image_free(last); nx2gpu_image_free(ids[TOTAL - 1]);
    qsort(ids, TOTAL, sizeof *ids, by_value);
    int twice = 0; for (uint32_t i = 1; i < TOTAL; i++) twice += ids[i] == ids[i - 1];
    CHECK(!twice);
    free(ids);
}

/* A full table says so, and one image less is enough to go on. A refusal of the driver has its VkResult, takes no slot and leaves nothing behind: with a full card there may be one for every texture of the game */
static void a_refusal_says_why(void)
{
    uint32_t limit = nx2gpu_image_limit(0), ids[4]; uint64_t st[6];
    CHECK(nx2gpu_image_limit(4) == 4);
    for (int i = 0; i < 4; i++) CHECK((ids[i] = image()));
    nx2gpu_stats(st); CHECK(st[3] == 4);   /* the images alive, not the ones made so far */
    CHECK(!image() && strstr(nx2gpu_error(), "the limit of 4 images alive"));
    nx2gpu_image_free(ids[2]);
    CHECK((ids[2] = filled(BLUE)) && is(ids[2], BLUE));
    CHECK(nx2gpu_image_limit(limit) == limit);
    int images_before = images_made, memories_before = memories_made;
    memory_result = VK_ERROR_OUT_OF_DEVICE_MEMORY;
    CHECK(!image() && strstr(nx2gpu_error(), "image memory: VkResult -2"));
    memory_result = VK_SUCCESS; bind_result = VK_ERROR_OUT_OF_HOST_MEMORY;
    CHECK(!image() && strstr(nx2gpu_error(), "vkBindImageMemory: VkResult -1"));
    bind_result = VK_SUCCESS;
    CHECK(images_made == images_before && memories_made == memories_before);
    uint32_t next = filled(RED); CHECK(is(next, RED)); nx2gpu_image_free(next);
    nx2gpu_stats(st); CHECK(st[3] == 4);
    for (int i = 0; i < 4; i++) nx2gpu_image_free(ids[i]);
    nx2gpu_stats(st); CHECK(st[3] == 0);
}

/* What still holds the id of a freed image does not reach the image that has its slot now, whatever it asks */
static void a_stale_id_reaches_nothing(void)
{
    uint32_t dead = filled(RED), dead_depth = nx2gpu_image(SIZE, SIZE, 1, 1, 1, D32, 0);
    CHECK(is(dead, RED));
    nx2gpu_image_free(dead_depth); nx2gpu_image_free(dead);
    uint32_t now = filled(BLUE), depth = nx2gpu_image(SIZE, SIZE, 1, 1, 1, D32, 0), other = filled(GREEN);
    CHECK((now & 0xFFFF) == (dead & 0xFFFF) && (depth & 0xFFFF) == (dead_depth & 0xFFFF));   /* the slots are the ones freed: without that the test shows nothing */
    uint8_t px[BYTES]; memset(px, 0x55, sizeof px);
    const int32_t at[3] = { 0, 0, 0 }; const uint32_t ext[3] = { SIZE, SIZE, 1 };
    CHECK(nx2gpu_upload(dead, px, BYTES, 0, 0, 0, 0, 0, SIZE, SIZE, 1) == -1 && strstr(nx2gpu_error(), "freed"));
    CHECK(nx2gpu_clear_color(dead, RED, 0, 0, 0, 0) == -1);
    CHECK(nx2gpu_clear_depth(dead_depth, 0.5f, 0) == -1);
    CHECK(nx2gpu_copy_image(other, dead, 0, 0, 0, 0, at, at, ext) == -1);
    CHECK(nx2gpu_copy_image(dead, other, 0, 0, 0, 0, at, at, ext) == -1);
    CHECK(nx2gpu_read(dead, px, BYTES) == -1);
    CHECK(nx2gpu_read_region(dead, px, BYTES, 0, 0, 0, 0, 0, SIZE, SIZE, 1) == -1);
    CHECK(nx2gpu_present(dead) == -1);
    nx2gpu_image_free(dead);                 /* freed twice */
    Nx2Draw d = draw_into(dead);             /* 1: skipped */
    CHECK(nx2gpu_draw(&d) == 1);
    d = draw_into(other); d.depth.image = dead_depth;
    CHECK(nx2gpu_draw(&d) == 1);
    d = draw_sampling(other, dead);
    CHECK(nx2gpu_draw(&d) == 1);
    CHECK(is(now, BLUE) && is(other, GREEN));
    d = draw_sampling(other, now);           /* and the id of now reaches it */
    CHECK(nx2gpu_draw(&d) == 0 && centre_is(other, BLUE));
    nx2gpu_image_free(now); nx2gpu_image_free(depth); nx2gpu_image_free(other);
}

/* A render pass stays open while the targets are the same ids: a target that was freed and made again is another pass */
static void a_target_in_the_slot_of_the_last_one(void)
{
    uint32_t source = filled(BLUE), first = filled(GREEN);
    Nx2Draw d = draw_sampling(first, source);
    CHECK(nx2gpu_draw(&d) == 0);
    nx2gpu_image_free(first);
    uint32_t second = filled(RED);
    d = draw_sampling(second, source);
    CHECK(nx2gpu_draw(&d) == 0 && centre_is(second, BLUE));
    nx2gpu_image_free(source); nx2gpu_image_free(second);
}

/* The samplers do not multiply with the images that are sampled: a device has few of them */
static void one_sampler_for_all_images(void)
{
    uint32_t target = filled(GREEN);
    Nx2Draw d = draw_sampling(target, target);
    uint32_t before = 0;
    for (int i = 0; i < 40; i++) {
        uint32_t t = filled(i & 1 ? RED : BLUE);
        d = draw_sampling(target, t);
        CHECK(nx2gpu_draw(&d) == 0 && centre_is(target, i & 1 ? RED : BLUE));
        nx2gpu_image_free(t);
        if (!i) before = nx2gpu_samplers();
    }
    CHECK(before >= 1 && nx2gpu_samplers() == before);
    nx2gpu_image_free(target);
}

/* Each thing a sampler is made of asks for another sampler, and what belongs to the view does not */
static void a_sampler_for_each_way_to_sample(void)
{
#define F(field) { #field, offsetof(Nx2Tex, field), 0, 0
    static const struct { const char *name; size_t at; int is_float, of_the_view; uint32_t u; float f; } fields[] = {
        F(min_filter), 1, 0 }, F(mag_filter), 1, 0 }, F(mip_mode), 1, 0 }, F(wrap_s), 1, 0 }, F(wrap_t), 1, 0 }, F(wrap_r), 1, 0 }, F(compare_enable), 1, 0 }, F(compare_op), 1, 0 }, F(border), 2, 0 },
        { "lod_min", offsetof(Nx2Tex, lod_min), 1, 0, 0, 1 }, { "lod_max", offsetof(Nx2Tex, lod_max), 1, 0, 0, 2 }, { "lod_bias", offsetof(Nx2Tex, lod_bias), 1, 0, 0, 0.5f }, { "aniso", offsetof(Nx2Tex, aniso), 1, 0, 0, 2 },
        { "base_level", offsetof(Nx2Tex, base_level), 0, 1, 1, 0 }, { "nlevels", offsetof(Nx2Tex, nlevels), 0, 1, 1, 0 }, { "swz", offsetof(Nx2Tex, swz), 0, 1, 2, 0 },
    };
#undef F
    uint32_t target = filled(GREEN), t = nx2gpu_image(SIZE, SIZE, 1, 1, 4, RGBA8, 0);
    Nx2Draw base = draw_sampling(target, t);
    base.tex[0].lod_max = 4; base.tex[0].aniso = 1;
    base.scissor[2] = base.scissor[3] = 0;   /* no pixel is drawn: only the samplers matter here */
    CHECK(t && nx2gpu_draw(&base) == 0);
    for (size_t i = 0; i < sizeof fields / sizeof *fields; i++) {
        Nx2Draw d = base; uint32_t before = nx2gpu_samplers();
        if (fields[i].is_float) memcpy((char *)&d.tex[0] + fields[i].at, &fields[i].f, 4); else memcpy((char *)&d.tex[0] + fields[i].at, &fields[i].u, 4);
        int drawn = nx2gpu_draw(&d) == 0 && nx2gpu_draw(&d) == 0 && nx2gpu_draw(&base) == 0;
        if (!drawn || nx2gpu_samplers() - before != !fields[i].of_the_view) { fprintf(stderr, "%s: %u new samplers (last error: %s)\n", fields[i].name, nx2gpu_samplers() - before, nx2gpu_error()); failures++; }
    }
    nx2gpu_image_free(t); nx2gpu_image_free(target);
}

/* An upload past the edge of the image is refused: the copy would write into whatever lies behind it in the card's memory */
static void an_upload_that_does_not_fit(void)
{
    static uint8_t px[4 * 16 * 16 * 4]; memset(px, 0x55, sizeof px);
#define UP(id, level, layer, x, y, z, w, h, d) nx2gpu_upload(id, px, 4 * (w) * (h) * (d), level, layer, x, y, z, w, h, d)
#define REFUSED(call) CHECK((call) == -1 && strstr(nx2gpu_error(), "does not fit"))
    uint32_t flat = filled(GREEN), layered = nx2gpu_image(SIZE, SIZE, 1, 3, 4, RGBA8, 0), deep = nx2gpu_image(SIZE, SIZE, 4, 1, 2, RGBA8, 1), blocks = nx2gpu_image(SIZE, SIZE, 1, 1, 3, BC1, 0);
    CHECK(layered && deep);
    REFUSED(UP(flat, 0, 0, 0, 0, 0, 16, 16, 1)); REFUSED(UP(flat, 0, 0, 1, 0, 0, SIZE, SIZE, 1)); REFUSED(UP(flat, 0, 0, 0, 1, 0, SIZE, SIZE, 1)); REFUSED(UP(flat, 0, 0, 0xFFFFFFFFu, 0, 0, 2, 2, 1));
    REFUSED(UP(flat, 1, 0, 0, 0, 0, 1, 1, 1)); REFUSED(UP(flat, 0, 1, 0, 0, 0, 1, 1, 1)); REFUSED(UP(flat, 0, 0, 0, 0, 1, 1, 1, 1)); REFUSED(UP(flat, 0, 0, 0, 0, 0, 1, 1, 2));
    CHECK(is(flat, GREEN));
    CHECK(UP(layered, 0, 2, 0, 0, 0, SIZE, SIZE, 1) == 0); CHECK(UP(layered, 3, 0, 0, 0, 0, 1, 1, 1) == 0); REFUSED(UP(layered, 3, 0, 0, 0, 0, 2, 1, 1)); REFUSED(UP(layered, 1, 0, 0, 0, 0, SIZE, SIZE, 1)); REFUSED(UP(layered, 4, 0, 0, 0, 0, 1, 1, 1));
    CHECK(UP(deep, 0, 0, 4, 4, 3, 4, 4, 1) == 0); REFUSED(UP(deep, 0, 0, 0, 0, 3, 1, 1, 2)); CHECK(UP(deep, 1, 0, 0, 0, 0, 4, 4, 2) == 0); REFUSED(UP(deep, 1, 0, 0, 0, 2, 1, 1, 1));
    if (blocks) {   /* a mip of 2x2 is one block of 4x4: games give either, and Vulkan takes the size up to the edge only */
        uint8_t out[8] = { 0 }; uint32_t odd = nx2gpu_image(10, 9, 1, 1, 1, BC1, 0);
        CHECK(nx2gpu_upload(blocks, px, 8, 2, 0, 0, 0, 0, 4, 4, 1) == 0 && nx2gpu_read_region(blocks, out, 8, 2, 0, 0, 0, 0, 2, 2, 1) == 0 && !memcmp(out, px, 8));
        CHECK(uploaded.width == 2 && uploaded.height == 2 && uploaded.depth == 1);
        CHECK(odd && nx2gpu_upload(odd, px, 8, 0, 0, 8, 8, 0, 4, 4, 1) == 0); CHECK(uploaded.width == 2 && uploaded.height == 1); nx2gpu_image_free(odd);
        CHECK(nx2gpu_upload(blocks, px, 8, 2, 0, 0, 0, 0, 2, 2, 1) == 0); CHECK(nx2gpu_upload(blocks, px, 8, 0, 0, 4, 4, 0, 4, 4, 1) == 0);
        REFUSED(nx2gpu_upload(blocks, px, 16, 2, 0, 0, 0, 0, 8, 4, 1)); REFUSED(nx2gpu_upload(blocks, px, 8, 0, 0, 8, 0, 0, 4, 4, 1));
    }
    nx2gpu_image_free(flat); nx2gpu_image_free(layered); nx2gpu_image_free(deep); nx2gpu_image_free(blocks);
}

/* ---- the replay: the image of a render target is asked once and kept by the texture's pointer ---- */
enum { OP_PROGRAM = 7, OP_BIND_STATE = 8, OP_DRAW = 11, OP_TARGETS = 12, PROGRAM = 0x1000, TARGET = 0x2000 };
static uint32_t target_id; static int target_asked;

static int program_cb(uint64_t program, ProgInfo *out)
{
    (void)program;
    out->nst = 2; out->st[0].module = vs; out->st[0].kind = 0; out->st[1].module = ps; out->st[1].kind = 1; out->st[1].nvn_stage = 1;
    return 0;
}
static int target_cb(uint64_t ptr, ImgInfo *out) { (void)ptr; target_asked++; out->id = target_id; out->w = out->h = SIZE; out->layers = 1; return 0; }

enum { COPY = 3, OR = 7 };   /* NVNlogicOp */
static void replay_draw_with(uint64_t logic_op)
{
    const uint64_t rec[] = { OP_BIND_STATE | 4ull << 32, 1 /* a colour state */, logic_op << 8 | 8 << 12 /* no alpha test */, 0, OP_PROGRAM | 3ull << 32, PROGRAM, 0x1F,
                             OP_TARGETS | 10ull << 32, 1, 0, 0, 0, 0, TARGET, 0, 0, 0,
                             OP_DRAW | 10ull << 32, 0, TRIANGLES, 0, 3, 0, 0, 0, 0, 1 };
    uint32_t stop = 0;
    nx2rep_begin();
    CHECK(nx2rep_run((const uint8_t *)rec, sizeof rec, &stop) == 0);
}
static void replay_draw(void) { replay_draw_with(COPY); }

static void a_render_target_made_again_at_its_address(void)
{
    nx2rep_callbacks(program_cb, NULL, target_cb, NULL);
    uint32_t first = target_id = filled(BLUE);
    replay_draw(); replay_draw();
    CHECK(!centre_is(first, BLUE) && target_asked == 1);
    /* the game initialises another texture at the address: the image is freed, and its slot goes to an image that is not the target */
    nx2gpu_image_free(first);
    uint32_t bystander = filled(GREEN);
    CHECK((bystander & 0xFFFF) == (first & 0xFFFF));
    replay_draw();   /* the replay was not told yet (the free and the message are two calls of another thread) */
    CHECK(is(bystander, GREEN));
    target_id = filled(BLUE); nx2rep_epoch(2);
    replay_draw();
    CHECK(is(bystander, GREEN)); CHECK(!centre_is(target_id, BLUE)); CHECK(target_asked == 2);
    /* the same when the first image stays alive (another texture shares it): the draws follow the pointer */
    uint32_t kept = target_id;
    CHECK(nx2gpu_clear_color(kept, RED, 0, 0, 0, 0) == 0);
    target_id = filled(BLUE); nx2rep_epoch(2);
    replay_draw();
    CHECK(is(kept, RED)); CHECK(!centre_is(target_id, BLUE)); CHECK(target_asked == 3);
    nx2gpu_image_free(bystander); nx2gpu_image_free(kept); nx2gpu_image_free(target_id);
}

/* A logic operation the device does not have: the draw is made without it, and counted for the report of the run ("state not applied") */
static void a_logic_operation_the_device_does_not_have(void)
{
    enum { NOT_APPLIED = 8 + 18 /* SK_LOGIC_OP */ };
    uint64_t before[256], after[256]; uint8_t plain[BYTES], with_or[BYTES];
    CHECK(!nx2gpu_logic_ops());
    nx2rep_callbacks(program_cb, NULL, target_cb, NULL); target_id = filled(BLUE); nx2rep_epoch(2);
    nx2rep_stats(before); replay_draw(); nx2rep_stats(after);
    CHECK(after[NOT_APPLIED] == before[NOT_APPLIED]); CHECK(nx2gpu_read(target_id, plain, BYTES) == 0);
    CHECK(nx2gpu_clear_color(target_id, BLUE, 0, 0, 0, 0) == 0);
    replay_draw_with(OR); nx2rep_stats(after);
    CHECK(after[NOT_APPLIED] == before[NOT_APPLIED] + 1); CHECK(after[0] == before[0] + 2);
    CHECK(nx2gpu_read(target_id, with_or, BYTES) == 0 && !memcmp(with_or, plain, BYTES)); CHECK(!centre_is(target_id, BLUE));
    nx2gpu_image_free(target_id);
}

int main(void)
{
    const char *want = getenv("NX2LINUX_GPU");
    if (nx2gpu_open(want && !strcmp(want, "soft"))) { fprintf(stderr, "SKIP: no Vulkan 1.3 device: %s\n", nx2gpu_error()); return 77; }
    vs = shader(NX2LINUX_SHADER_DIR "/triangle.vert.spv"); ps = shader(NX2LINUX_SHADER_DIR "/triangle.frag.spv"); ps_sampled = shader(NX2LINUX_SHADER_DIR "/sampled.frag.spv");
    CHECK(vs && ps && ps_sampled);
    CHECK(nx2gpu_abi() == 5);   /* horizon_gpu.py: ABI */
    int images_before = images_made, memories_before = memories_made, views_before = views_made;
    a_refusal_says_why();
    a_stale_id_reaches_nothing();
    a_target_in_the_slot_of_the_last_one();
    one_sampler_for_all_images();
    a_sampler_for_each_way_to_sample();
    an_upload_that_does_not_fit();
    a_render_target_made_again_at_its_address();
    a_logic_operation_the_device_does_not_have();
    more_images_than_slots();
    CHECK(images_made == images_before && memories_made == memories_before && views_made == views_before);   /* every image was given back to the driver, with its views */
    if (failures) { fprintf(stderr, "%d failures on %s\n", failures, nx2gpu_name()); return 1; }
    printf("gpu images: ok on %s\n", nx2gpu_name());
    return 0;
}
