#include <limits.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>

#define ZSTD_STATIC_LINKING_ONLY
#include "zstd.h"
#include "zdict.h"

size_t tlog_zstd_compress_bound(size_t src_len) {
    return ZSTD_compressBound(src_len);
}

static int32_t clamp_level(int32_t level) {
    if (level < 1) return 1;
    int32_t max_l = ZSTD_maxCLevel();
    if (level > max_l) return max_l;
    return level;
}

static uint32_t pick_window_log(size_t src_len, size_t dict_len, int32_t req_wlog) {
    if (req_wlog > 0) {
        if (req_wlog < 10) return 10u;
        if (req_wlog > 27) return 27u;
        return (uint32_t)req_wlog;
    }
    size_t need = src_len + dict_len;
    uint32_t wl = 17u;
    while (wl < 26u && (((size_t)1u) << wl) < need) {
        wl++;
    }
    return wl;
}

uint64_t tlog_zstd_cctx_create(void) {
    ZSTD_CCtx* cctx = ZSTD_createCCtx();
    return (uint64_t)(uintptr_t)cctx;
}

void tlog_zstd_cctx_free(uint64_t cctx_h) {
    if (cctx_h != 0u) {
        ZSTD_freeCCtx((ZSTD_CCtx*)(uintptr_t)cctx_h);
    }
}

uint64_t tlog_zstd_dctx_create(void) {
    ZSTD_DCtx* dctx = ZSTD_createDCtx();
    if (dctx) {
        (void)ZSTD_DCtx_setParameter(dctx, ZSTD_d_windowLogMax, 28);
    }
    return (uint64_t)(uintptr_t)dctx;
}

void tlog_zstd_dctx_free(uint64_t dctx_h) {
    if (dctx_h != 0u) {
        ZSTD_freeDCtx((ZSTD_DCtx*)(uintptr_t)dctx_h);
    }
}

int64_t tlog_zstd_compress(
    const uint8_t* src,
    size_t src_len,
    uint8_t* dst,
    size_t dst_cap,
    int32_t level,
    int32_t enable_ldm,
    int32_t window_log
) {
    ZSTD_CCtx* cctx = ZSTD_createCCtx();
    if (!cctx) return -1;
    int32_t lv = clamp_level(level);
    size_t r = ZSTD_CCtx_setParameter(cctx, ZSTD_c_compressionLevel, lv);
    if (ZSTD_isError(r)) { ZSTD_freeCCtx(cctx); return -2; }
    r = ZSTD_CCtx_setParameter(cctx, ZSTD_c_checksumFlag, 1);
    if (ZSTD_isError(r)) { ZSTD_freeCCtx(cctx); return -3; }
    if (window_log > 0) {
        uint32_t wl = pick_window_log(src_len, 0, window_log);
        r = ZSTD_CCtx_setParameter(cctx, ZSTD_c_windowLog, (int)wl);
        if (ZSTD_isError(r)) { ZSTD_freeCCtx(cctx); return -4; }
    }
    if (enable_ldm != 0) {
        r = ZSTD_CCtx_setParameter(cctx, ZSTD_c_enableLongDistanceMatching, 1);
        if (ZSTD_isError(r)) { ZSTD_freeCCtx(cctx); return -5; }
    }
#ifdef ZSTD_MULTITHREAD
    if (src_len >= 524288u && lv >= 9) {
        (void)ZSTD_CCtx_setParameter(cctx, ZSTD_c_nbWorkers, 4);
    }
#endif
    size_t written = ZSTD_compress2(cctx, dst, dst_cap, src, src_len);
    ZSTD_freeCCtx(cctx);
    if (ZSTD_isError(written)) return -1000 - (int64_t)ZSTD_getErrorCode(written);
    return (int64_t)written;
}

int64_t tlog_zstd_compress_with_dict(
    const uint8_t* src,
    size_t src_len,
    const uint8_t* dict,
    size_t dict_len,
    int32_t raw_content,
    uint8_t* dst,
    size_t dst_cap,
    int32_t level,
    int32_t enable_ldm,
    int32_t window_log
) {
    ZSTD_CCtx* cctx = ZSTD_createCCtx();
    if (!cctx) return -1;
    int32_t lv = clamp_level(level);
    size_t r = ZSTD_CCtx_setParameter(cctx, ZSTD_c_compressionLevel, lv);
    if (ZSTD_isError(r)) { ZSTD_freeCCtx(cctx); return -2; }
    r = ZSTD_CCtx_setParameter(cctx, ZSTD_c_checksumFlag, 1);
    if (ZSTD_isError(r)) { ZSTD_freeCCtx(cctx); return -3; }
    if (window_log > 0) {
        uint32_t wl = pick_window_log(src_len, dict_len, window_log);
        r = ZSTD_CCtx_setParameter(cctx, ZSTD_c_windowLog, (int)wl);
        if (ZSTD_isError(r)) { ZSTD_freeCCtx(cctx); return -4; }
    }
    if (enable_ldm != 0) {
        r = ZSTD_CCtx_setParameter(cctx, ZSTD_c_enableLongDistanceMatching, 1);
        if (ZSTD_isError(r)) { ZSTD_freeCCtx(cctx); return -5; }
    }
#ifdef ZSTD_MULTITHREAD
    if (src_len >= 524288u && lv >= 9) {
        (void)ZSTD_CCtx_setParameter(cctx, ZSTD_c_nbWorkers, 4);
    }
#endif
    ZSTD_dictContentType_e dct = (raw_content != 0) ? ZSTD_dct_rawContent : ZSTD_dct_auto;
    r = ZSTD_CCtx_loadDictionary_advanced(cctx, dict, dict_len, ZSTD_dlm_byRef, dct);
    if (ZSTD_isError(r)) { ZSTD_freeCCtx(cctx); return -6; }
    size_t written = ZSTD_compress2(cctx, dst, dst_cap, src, src_len);
    ZSTD_freeCCtx(cctx);
    if (ZSTD_isError(written)) return -1000 - (int64_t)ZSTD_getErrorCode(written);
    return (int64_t)written;
}

uint64_t tlog_zstd_cdict_create(
    const uint8_t* dict,
    size_t dict_len,
    int32_t raw_content,
    int32_t level
) {
    if (!dict && dict_len > 0) return 0u;
    int32_t lv = clamp_level(level);
    uint32_t min_wl = pick_window_log(2097152u, dict_len, 0);
    ZSTD_CCtx_params* cparams = ZSTD_createCCtxParams();
    if (!cparams) return 0u;
    (void)ZSTD_CCtxParams_setParameter(cparams, ZSTD_c_compressionLevel, lv);
    (void)ZSTD_CCtxParams_setParameter(cparams, ZSTD_c_windowLog, (int)min_wl);
    (void)ZSTD_CCtxParams_setParameter(cparams, ZSTD_c_checksumFlag, 1);
    ZSTD_dictContentType_e dct = (raw_content != 0) ? ZSTD_dct_rawContent : ZSTD_dct_auto;
    ZSTD_CDict* cd = ZSTD_createCDict_advanced2(
        dict, dict_len, ZSTD_dlm_byCopy, dct, cparams, ZSTD_defaultCMem
    );
    ZSTD_freeCCtxParams(cparams);
    return (uint64_t)(uintptr_t)cd;
}

int64_t tlog_zstd_compress_using_cdict_ctx(
    uint64_t cctx_h,
    uint64_t cdict_h,
    const uint8_t* src,
    size_t src_len,
    uint8_t* dst,
    size_t dst_cap,
    int32_t level,
    int32_t dict_len_hint
) {
    if (cctx_h == 0u || cdict_h == 0u) return -1;
    ZSTD_CCtx* cctx = (ZSTD_CCtx*)(uintptr_t)cctx_h;
    ZSTD_CDict* cd = (ZSTD_CDict*)(uintptr_t)cdict_h;
    int32_t lv = clamp_level(level);
    uint32_t wl = pick_window_log(src_len, (size_t)(dict_len_hint > 0 ? dict_len_hint : 0), 0);
    size_t r = ZSTD_CCtx_reset(cctx, ZSTD_reset_session_only);
    if (ZSTD_isError(r)) return -2;
    r = ZSTD_CCtx_setParameter(cctx, ZSTD_c_compressionLevel, lv);
    if (ZSTD_isError(r)) return -3;
    r = ZSTD_CCtx_setParameter(cctx, ZSTD_c_windowLog, (int)wl);
    if (ZSTD_isError(r)) return -4;
    r = ZSTD_CCtx_setParameter(cctx, ZSTD_c_checksumFlag, 1);
    if (ZSTD_isError(r)) return -5;
    r = ZSTD_CCtx_refCDict(cctx, cd);
    if (ZSTD_isError(r)) return -6;
    size_t written = ZSTD_compress2(cctx, dst, dst_cap, src, src_len);
    if (ZSTD_isError(written)) return -1000 - (int64_t)ZSTD_getErrorCode(written);
    return (int64_t)written;
}

int64_t tlog_zstd_compress_ref_prefix_ctx(
    uint64_t cctx_h,
    const uint8_t* dict,
    size_t dict_len,
    const uint8_t* src,
    size_t src_len,
    uint8_t* dst,
    size_t dst_cap,
    int32_t level,
    int32_t enable_ldm,
    int32_t window_log,
    int32_t nb_workers
) {
    if (cctx_h == 0u) return -1;
    ZSTD_CCtx* cctx = (ZSTD_CCtx*)(uintptr_t)cctx_h;
    int32_t lv = clamp_level(level);
    uint32_t wl = pick_window_log(src_len, dict_len, window_log);
    size_t r = ZSTD_CCtx_reset(cctx, ZSTD_reset_session_and_parameters);
    if (ZSTD_isError(r)) return -2;
    r = ZSTD_CCtx_setParameter(cctx, ZSTD_c_compressionLevel, lv);
    if (ZSTD_isError(r)) return -3;
    r = ZSTD_CCtx_setParameter(cctx, ZSTD_c_windowLog, (int)wl);
    if (ZSTD_isError(r)) return -4;
    r = ZSTD_CCtx_setParameter(cctx, ZSTD_c_checksumFlag, 1);
    if (ZSTD_isError(r)) return -5;
    if (enable_ldm != 0) {
        r = ZSTD_CCtx_setParameter(cctx, ZSTD_c_enableLongDistanceMatching, 1);
        if (ZSTD_isError(r)) return -6;
    }
#ifdef ZSTD_MULTITHREAD
    if (nb_workers > 1 && src_len >= 524288u) {
        (void)ZSTD_CCtx_setParameter(cctx, ZSTD_c_nbWorkers, nb_workers);
    }
#else
    (void)nb_workers;
#endif
    if (dict && dict_len > 0) {
        r = ZSTD_CCtx_refPrefix_advanced(cctx, dict, dict_len, ZSTD_dct_rawContent);
        if (ZSTD_isError(r)) return -7;
    }
    size_t written = ZSTD_compress2(cctx, dst, dst_cap, src, src_len);
    if (ZSTD_isError(written)) return -1000 - (int64_t)ZSTD_getErrorCode(written);
    return (int64_t)written;
}

void tlog_zstd_cdict_free(uint64_t cdict_h) {
    if (cdict_h == 0u) return;
    ZSTD_freeCDict((ZSTD_CDict*)(uintptr_t)cdict_h);
}

uint64_t tlog_zstd_ddict_create(
    const uint8_t* dict,
    size_t dict_len,
    int32_t raw_content
) {
    if (!dict && dict_len > 0) return 0u;
    ZSTD_dictContentType_e dct = (raw_content != 0) ? ZSTD_dct_rawContent : ZSTD_dct_auto;
    ZSTD_DDict* dd = ZSTD_createDDict_advanced(
        dict, dict_len, ZSTD_dlm_byCopy, dct, ZSTD_defaultCMem
    );
    return (uint64_t)(uintptr_t)dd;
}

uint64_t tlog_zstd_ddict_create_ref(
    const uint8_t* dict,
    size_t dict_len,
    int32_t raw_content
) {
    if (!dict && dict_len > 0) return 0u;
    ZSTD_dictContentType_e dct = (raw_content != 0) ? ZSTD_dct_rawContent : ZSTD_dct_auto;
    ZSTD_DDict* dd = ZSTD_createDDict_advanced(
        dict, dict_len, ZSTD_dlm_byRef, dct, ZSTD_defaultCMem
    );
    return (uint64_t)(uintptr_t)dd;
}

int64_t tlog_zstd_frame_content_size(const uint8_t* src, size_t src_len) {
    if (!src || src_len == 0) return -2;
    unsigned long long fcs = ZSTD_getFrameContentSize(src, src_len);
    if (fcs == ZSTD_CONTENTSIZE_ERROR) return -2;
    if (fcs == ZSTD_CONTENTSIZE_UNKNOWN) return -1;
    if (fcs > (unsigned long long)INT64_MAX) return -3;
    return (int64_t)fcs;
}

int64_t tlog_zstd_decompress(
    const uint8_t* src,
    size_t src_len,
    uint8_t* dst,
    size_t dst_cap
) {
    ZSTD_DCtx* dctx = ZSTD_createDCtx();
    if (!dctx) return -1;
    size_t r = ZSTD_DCtx_setParameter(dctx, ZSTD_d_windowLogMax, 28);
    if (ZSTD_isError(r)) { ZSTD_freeDCtx(dctx); return -2; }
    size_t written = ZSTD_decompressDCtx(dctx, dst, dst_cap, src, src_len);
    ZSTD_freeDCtx(dctx);
    if (ZSTD_isError(written)) return -1000 - (int64_t)ZSTD_getErrorCode(written);
    return (int64_t)written;
}

int64_t tlog_zstd_decompress_ctx(
    uint64_t dctx_h,
    const uint8_t* src,
    size_t src_len,
    uint8_t* dst,
    size_t dst_cap
) {
    if (dctx_h == 0u) return -1;
    ZSTD_DCtx* dctx = (ZSTD_DCtx*)(uintptr_t)dctx_h;
    size_t r = ZSTD_DCtx_reset(dctx, ZSTD_reset_session_only);
    if (ZSTD_isError(r)) return -2;
    r = ZSTD_DCtx_setParameter(dctx, ZSTD_d_windowLogMax, 28);
    if (ZSTD_isError(r)) return -3;
    r = ZSTD_DCtx_refDDict(dctx, NULL);
    if (ZSTD_isError(r)) return -4;
    size_t written = ZSTD_decompressDCtx(dctx, dst, dst_cap, src, src_len);
    if (ZSTD_isError(written)) return -1000 - (int64_t)ZSTD_getErrorCode(written);
    return (int64_t)written;
}

int64_t tlog_zstd_decompress_using_ddict_ctx(
    uint64_t dctx_h,
    uint64_t ddict_h,
    const uint8_t* src,
    size_t src_len,
    uint8_t* dst,
    size_t dst_cap
) {
    if (dctx_h == 0u || ddict_h == 0u) return -1;
    ZSTD_DCtx* dctx = (ZSTD_DCtx*)(uintptr_t)dctx_h;
    ZSTD_DDict* dd = (ZSTD_DDict*)(uintptr_t)ddict_h;
    size_t r = ZSTD_DCtx_reset(dctx, ZSTD_reset_session_only);
    if (ZSTD_isError(r)) return -2;
    r = ZSTD_DCtx_setParameter(dctx, ZSTD_d_windowLogMax, 28);
    if (ZSTD_isError(r)) return -3;
    r = ZSTD_DCtx_refDDict(dctx, dd);
    if (ZSTD_isError(r)) return -4;
    size_t written = ZSTD_decompressDCtx(dctx, dst, dst_cap, src, src_len);
    if (ZSTD_isError(written)) return -1000 - (int64_t)ZSTD_getErrorCode(written);
    return (int64_t)written;
}

void tlog_zstd_ddict_free(uint64_t ddict_h) {
    if (ddict_h == 0u) return;
    ZSTD_freeDDict((ZSTD_DDict*)(uintptr_t)ddict_h);
}

int64_t tlog_zstd_train_dict(
    const uint8_t* samples,
    size_t total_samples_len,
    const size_t* sample_sizes,
    size_t num_samples,
    uint8_t* dst,
    size_t dst_cap
) {
    (void)total_samples_len;
    if (!samples || !sample_sizes || num_samples == 0 || !dst || dst_cap == 0) {
        return -1;
    }
    if (num_samples > (size_t)UINT_MAX) {
        return -2;
    }
    size_t written = ZDICT_trainFromBuffer(dst, dst_cap, samples, sample_sizes, (unsigned)num_samples);
    if (ZDICT_isError(written)) return -1000 - (int64_t)ZSTD_getErrorCode(written);
    return (int64_t)written;
}

uint32_t tlog_zstd_get_dict_id(const uint8_t* dict, size_t dict_len) {
    if (!dict || dict_len == 0) return 0u;
    return ZDICT_getDictID(dict, dict_len);
}
