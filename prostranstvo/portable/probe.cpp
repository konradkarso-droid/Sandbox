// Fixed Windows x64 probe for the pinned llama.cpp ABI. Runs only in the worker.
#include <windows.h>
#include <fcntl.h>
#include <io.h>
#include <cmath>
#include <cstring>
#include <memory>
#include <llama.h>

namespace {
struct Placement {
    // The global CPU buffer type has a null device in b13368. Compare the
    // selected device's actual buffer type, also rejecting CUDA host buffers.
    ggml_backend_buffer_type_t expected;
    decltype(&ggml_backend_buffer_get_type) type;
    bool seen = false;
    bool wrong = false;
};

bool observe(ggml_tensor * t, bool ask, void * data) {
    auto & p = *static_cast<Placement *>(data);
    if (!ask) return !p.wrong;
    if (t->op == GGML_OP_MUL_MAT || t->op == GGML_OP_MUL_MAT_ID ||
        t->op == GGML_OP_SSM_SCAN || t->op == GGML_OP_SSM_CONV) {
        p.seen = true;
        if (!t->buffer || p.type(t->buffer) != p.expected) p.wrong = true;
    }
    return p.wrong;
}

#define BIND(module, fn) \
    auto fn = reinterpret_cast<decltype(&::fn)>(GetProcAddress(module, #fn)); \
    if (!fn) return -1

int generate(FILE * file) {
    auto lib = LoadLibraryW(L"llama.dll");
    auto gg = GetModuleHandleW(L"ggml.dll");
    auto base = GetModuleHandleW(L"ggml-base.dll");
    if (!lib || !gg || !base) return -1;
    BIND(gg, ggml_backend_load);
    BIND(base, ggml_backend_reg_dev_count);
    BIND(base, ggml_backend_reg_dev_get);
    BIND(base, ggml_backend_dev_description);
    BIND(base, ggml_backend_buffer_get_type);
    BIND(base, ggml_backend_dev_buffer_type);
    BIND(lib, llama_backend_init);
    BIND(lib, llama_model_default_params);
    BIND(lib, llama_model_load_from_file_ptr);
    BIND(lib, llama_model_free);
    BIND(lib, llama_model_meta_val_str);
    BIND(lib, llama_context_default_params);
    BIND(lib, llama_init_from_model);
    BIND(lib, llama_free);
    BIND(lib, llama_model_get_vocab);
    BIND(lib, llama_vocab_n_tokens);
    BIND(lib, llama_tokenize);
    BIND(lib, llama_batch_get_one);
    BIND(lib, llama_decode);
    BIND(lib, llama_get_logits_ith);
    BIND(lib, llama_vocab_is_eog);

    // CPU backend is needed for tokenization and host buffers even with all layers on CUDA.
    auto cpu = ggml_backend_load("ggml-cpu-x64.dll");
    if (!cpu || ggml_backend_reg_dev_count(cpu) != 1) return -1;
    auto mp = llama_model_default_params();
    mp.load_mode = LLAMA_LOAD_MODE_MMAP;
    ggml_backend_dev_t devices[] = {nullptr, nullptr};
    mp.devices = devices;
#ifdef STORIES_TEST
    const char * arch = "llama";
    auto target = ggml_backend_reg_dev_get(cpu, 0);
    mp.n_gpu_layers = 0;
#else
    const char * arch = "falcon-h1";
    auto gpu = ggml_backend_load("ggml-cuda.dll");
    if (!gpu || ggml_backend_reg_dev_count(gpu) != 1) return -2;
    auto target = ggml_backend_reg_dev_get(gpu, 0);
    if (!target || std::strcmp(ggml_backend_dev_description(target), "NVIDIA GeForce RTX 3060")) return -2;
    devices[0] = target;
    mp.split_mode = LLAMA_SPLIT_MODE_NONE;
    mp.main_gpu = 0;
    mp.n_gpu_layers = -1;
#endif
    llama_backend_init();
    std::unique_ptr<llama_model, decltype(llama_model_free)> model(
        llama_model_load_from_file_ptr(file, mp), llama_model_free);
    char actual[64] = {};
    if (!model || llama_model_meta_val_str(model.get(), "general.architecture", actual, sizeof(actual)) < 1 ||
        std::strcmp(actual, arch)) return -3;
    auto cp = llama_context_default_params();
    cp.n_ctx = 128;
    cp.n_batch = cp.n_ubatch = 64;
    cp.n_threads = cp.n_threads_batch = 1;
    Placement placement{ggml_backend_dev_buffer_type(target), ggml_backend_buffer_get_type};
    if (!placement.expected) return -5;
    cp.cb_eval = observe;
    cp.cb_eval_user_data = &placement;
    std::unique_ptr<llama_context, decltype(llama_free)> ctx(
        llama_init_from_model(model.get(), cp), llama_free);
    if (!ctx) return -4;
    auto vocab = llama_model_get_vocab(model.get());
    constexpr char prompt[] = "Once upon a time";
    llama_token tokens[64];
    int n = llama_tokenize(vocab, prompt, sizeof(prompt)-1, tokens, 64, true, false);
    int size = llama_vocab_n_tokens(vocab);
    if (n <= 0 || n > 64 || size <= 1) return -4;
    int count = 0;
    while (count < 8) {
        placement.seen = false;
        int result = llama_decode(ctx.get(), llama_batch_get_one(tokens, n));
        if (placement.wrong || !placement.seen) return -5;
        if (result != 0) return -4;
        const float * logits = llama_get_logits_ith(ctx.get(), -1);
        if (!logits) return -4;
        int best = 0;
        for (int i = 0; i < size; ++i) {
            if (!std::isfinite(logits[i])) return -4;
            if (logits[i] > logits[best]) best = i;
        }
        if (llama_vocab_is_eog(vocab, best)) break;
        tokens[0] = best;
        ++count;
        n = 1;
    }
    return count ? count : -4;
}
} // namespace

extern "C" __declspec(dllexport) int probe(intptr_t inherited) {
    // Shared UCRT with llama.dll. Only this process's copy of the handle is closed.
    int fd = _open_osfhandle(inherited, _O_BINARY | _O_RDONLY);
    if (fd < 0) return -3;
    FILE * file = _fdopen(fd, "rb");
    if (!file) { _close(fd); return -3; }
    int result = -4;
    try { result = generate(file); } catch (...) {}
    fclose(file);
    return result;
}
