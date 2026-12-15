// CUDA-Q SDK adapter only: Aether owns circuits, validation, optimizers and
// the reference simulator. No C++ container or exception crosses this ABI.
#include "cudaq/builder/kernel_builder.h"
#include "provider.h"
#ifdef AQ_SAMPLER
#include "cudaq/algorithms/sample.h"
#include "nvqir/CircuitSimulator.h"
extern "C" nvqir::CircuitSimulator *getCircuitSimulator();
#else
#include "cudaq/algorithms/get_state.h"
#endif
#include <algorithm>
#include <cstdio>
#include <string>
#ifndef AQ_TARGET
#define AQ_TARGET AQ_QPP
#define AQ_NAME "qpp"
#define AQ_SDK "unknown"
#endif
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <cstdlib>
#include <exception>
#include <mutex>
#include <vector>
struct AetherTemplateGate { AetherQuantumGate gate; std::int64_t slot; };
static_assert(sizeof(AetherTemplateGate)==32 && offsetof(AetherTemplateGate,slot)==24);
static const AetherQuantumGate &gate_of(const AetherQuantumGate &g) { return g; }
static const AetherQuantumGate &gate_of(const AetherTemplateGate &g) { return g.gate; }
static std::int64_t slot_of(const AetherQuantumGate &) { return -1; }
static std::int64_t slot_of(const AetherTemplateGate &g) { return g.slot; }
static_assert(sizeof(AetherQuantumGate)==24 && offsetof(AetherQuantumGate,angle)==16);
static_assert(sizeof(AetherComplex64)==16);
static std::mutex sdk_mutex;
static int failure(int code,const char *message,char *error,std::uint64_t capacity) noexcept {
  if(error && capacity) { auto n=std::strlen(message); if(n>=capacity)n=capacity-1; std::memcpy(error,message,n);error[n]=0; }
  return code;
}
extern "C" std::uint32_t aether_cudaq_abi_version() noexcept { return 1; }

// Both execution and IR export consume precisely this validated gate stream.
template <typename Record, typename Consumer>
static int with_kernel(std::uint32_t qubits, const Record *gates,
                       std::uint64_t count, std::uint32_t slots, char *error, std::uint64_t error_capacity,
                       Consumer &&consume, bool cancel_single_x=false) noexcept {
  if (!qubits || qubits > 62 || (count && !gates))
    return failure(1, "invalid circuit", error, error_capacity);
  for(std::uint64_t i=0;i<count;++i) {
    const auto &g=gate_of(gates[i]);
    const auto slot=slot_of(gates[i]);
    if (slot < -1 || (slot >= 0 && (slot >= slots || g.kind < 5 || g.kind > 7)))
      return failure(1,"invalid rotation parameter slot",error,error_capacity);
    if(g.kind<1 || g.kind>10 || g.target>=qubits || !std::isfinite(g.angle) ||
       (g.kind>=8 && (g.control>=qubits || g.control==g.target)))
      return failure(1,"invalid gate",error,error_capacity);
  }
  try {
    std::lock_guard<std::mutex> lock(sdk_mutex);
    // The public builder takes its function signature at construction. Match the
    // Aether slot count exactly, including declared but unused parameters.
    double scalar = 0.0;
    std::vector<cudaq::detail::KernelBuilderType> types(slots, cudaq::detail::convertArgumentTypeToMLIR(scalar));
    cudaq::kernel_builder<> kernel(types);
    auto q=kernel.qalloc(qubits);
    for(std::uint64_t i=0;i<count;++i) {
      const auto &g=gate_of(gates[i]);auto target=q[g.target];
      switch(g.kind) {
        case 1:kernel.h(target);break;
        case 2:if (!cancel_single_x) kernel.x(target);break;
        case 3:kernel.y(target);break;case 4:kernel.z(target);break;
        case 5:case 6:case 7: {
          auto rotate=[&](auto &angle) {
            if(g.kind==5) kernel.rx(angle,target);
            else if(g.kind==6) kernel.ry(angle,target);
            else kernel.rz(angle,target);
          };
          const auto slot=slot_of(gates[i]);
          if(slot<0) rotate(g.angle);
          else rotate(kernel.getArguments()[static_cast<std::size_t>(slot)]);
          break;
        }
        case 8:kernel.x<cudaq::ctrl>(q[g.control],target);break;
        case 9:kernel.z<cudaq::ctrl>(q[g.control],target);break;
        case 10:kernel.swap(q[g.control],target);break;
      }
    }
#ifdef AQ_SAMPLER
    kernel.mz(q);
#endif
    return consume(kernel);
  } catch(const std::exception &e) {return failure(100,e.what(),error,error_capacity);}
  catch(...) {return failure(100,"unknown CUDA-Q exception",error,error_capacity);}
}

extern "C" std::int32_t aether_cudaq_query_v1(std::uint32_t bytes,
    AetherCudaqInfo *out, char *error, std::uint64_t capacity) noexcept {
  static_assert(sizeof(AetherCudaqInfo) == 96);
  if (error && capacity) error[0] = 0;
  if (!out || bytes != sizeof(*out))
    return failure(AQ_ABI, "invalid capability record size", error, capacity);
  *out = {};
  out->version = 1;
  out->bytes = sizeof(*out);
  out->target = AQ_TARGET;
  std::snprintf(out->sdk, sizeof(out->sdk), "%s", AQ_SDK);
  std::snprintf(out->name, sizeof(out->name), "%s", AQ_NAME);
#ifdef AQ_SAMPLER
  try {
    std::lock_guard<std::mutex> lock(sdk_mutex);
    const auto *sim = getCircuitSimulator();
    if (!sim || sim->name() != AQ_NAME)
      return failure(AQ_UNAVAILABLE, "loaded simulator does not match requested target", error, capacity);
  } catch (...) {
    return failure(AQ_UNAVAILABLE, "cannot initialize requested simulator", error, capacity);
  }
  out->features = AQ_SHOTS | AQ_FLIP_X;
  out->gates = 0x71e; // bits 1..4 and 8..10, no continuous rotations
  out->max_qubits = 20; // dense uint64 histogram, not a state vector
  out->max_shots = AQ_MAX_SHOTS;
#else
  out->features = AQ_FP64_STATE | AQ_QUAKE | AQ_TEMPLATE;
  out->gates = 0x7fe;
  out->max_qubits = 24;
#endif
  if (AQ_TARGET == AQ_CUSTABILIZER || AQ_TARGET == AQ_CUSTATEVEC)
    out->features |= AQ_GPU_TARGET;
  return 0;
}

#ifdef AQ_SAMPLER
// cudaq.clifford.v1. Terminal readout only. A batch of one can take the
// upstream CPU fallback even on the GPU target, so it is never admitted.
extern "C" std::int32_t aether_cudaq_clifford_v1(std::uint32_t qubits,
    const AetherQuantumGate *gates, std::uint64_t count, std::uint32_t shots,
    double flip_x, std::uint64_t *bins, std::uint64_t capacity,
    char *error, std::uint64_t error_capacity) noexcept {
  if (error && error_capacity) error[0] = 0;
  if (!qubits || qubits > 20 || !bins || capacity != (std::uint64_t{1} << qubits) ||
      count > AQ_MAX_GATES || (count && !gates) || shots < 2 || shots > AQ_MAX_SHOTS ||
      !(flip_x >= 0 && flip_x <= 1))
    return failure(1, "invalid Clifford histogram request", error, error_capacity);
  for (std::uint64_t i = 0; i < count; ++i)
    if (gates[i].kind >= 5 && gates[i].kind <= 7)
      return failure(AQ_UNAVAILABLE, "Clifford sampling does not accept rotation gates", error, error_capacity);
  AetherCudaqInfo info;
  if (auto rc = aether_cudaq_query_v1(sizeof(info), &info, error, error_capacity))
    return rc;
  return with_kernel(qubits, gates, count, 0, error, error_capacity, [&](auto &kernel) {
    cudaq::sample_options options;
    options.shots = shots;
    // At p=1 an unconditional X followed by its bit flip is exactly I.
    // Keep controlled gates intact and avoid Stim's open-interval sampler.
    if (flip_x > 0 && flip_x < 1)
      options.noise.add_all_qubit_channel("x", cudaq::bit_flip_channel(flip_x));
    const auto counts = cudaq::sample(options, kernel);
    std::vector<std::uint64_t> scratch(capacity);
    std::uint64_t total = 0;
    for (const auto &[key, n] : counts) {
      if (key.size() != qubits || n > shots - total)
        return failure(AQ_INVALID_RESULT, "invalid SDK histogram shape", error, error_capacity);
      std::uint64_t index = 0;
      for (std::uint32_t i = 0; i < qubits; ++i) {
        if (key[i] != '0' && key[i] != '1')
          return failure(AQ_INVALID_RESULT, "nonbinary SDK outcome", error, error_capacity);
        index |= std::uint64_t(key[i] == '1') << i; // SDK leftmost bit is logical q0
      }
      scratch[index] += n;
      total += n;
    }
    if (total != shots)
      return failure(AQ_INVALID_RESULT, "incomplete SDK histogram", error, error_capacity);
    std::copy(scratch.begin(), scratch.end(), bins);
    return 0;
  }, flip_x == 1.0);
}
#else
extern "C" std::int32_t aether_cudaq_state(std::uint32_t qubits,
    const AetherQuantumGate *gates,std::uint64_t count,AetherComplex64 *output,
    std::uint64_t capacity,char *error,std::uint64_t error_capacity,std::int32_t *on_gpu) noexcept {
  if(error && error_capacity)error[0]=0;
  if(on_gpu)*on_gpu=0;
  if(!qubits || qubits>24 || !output || capacity!=(std::uint64_t{1}<<qubits))
    return failure(1,"invalid circuit or state buffer",error,error_capacity);
  return with_kernel(qubits, gates, count, 0, error, error_capacity, [&](auto &kernel) {
    auto state=cudaq::get_state(kernel);
    if(state.get_precision()!=cudaq::SimulationState::precision::fp64)
      return failure(100,"CUDA-Q backend must use fp64 state-vector precision",error,error_capacity);
    std::vector<std::complex<double>> host(capacity);
    if(state.is_on_gpu())state.to_host(host.data(),capacity);
    else {
      // CUDA-Q operator[] uses display (big-endian) indices. Tensor storage
      // and to_host use logical little-endian wires, matching Aether's ABI.
      const auto tensor=state.get_tensor();
      if(tensor.extents.size()!=1 || tensor.extents[0]!=capacity)
        return failure(100,"CUDA-Q backend did not return a state vector",error,error_capacity);
      const auto *data=static_cast<const std::complex<double> *>(tensor.data);
      std::copy(data,data+capacity,host.begin());
    }
    for(std::uint64_t i=0;i<capacity;++i)output[i]={host[i].real(),host[i].imag()};
    if(on_gpu)*on_gpu=state.is_on_gpu()?1:0;
    return 0;
  });
}

template <typename Record>
static std::int32_t export_kernel(std::uint32_t qubits,
    const Record *gates, std::uint64_t count, std::uint32_t slots, std::uint64_t max_bytes,
    char **output, std::uint64_t *length, char *error, std::uint64_t error_capacity) noexcept {
  if (error && error_capacity) error[0] = 0;
  if (output) *output = nullptr;
  if (length) *length = 0;
  if (!output || !length)
    return failure(1, "missing Quake output fields", error, error_capacity);
  // Each serialized f64 argument needs at least three characters. Reject an
  // impossible text budget before allocating SDK descriptors for the signature.
  if (slots && static_cast<std::uint64_t>(slots)*3 >= max_bytes)
    return failure(3, "Quake signature exceeds byte budget", error, error_capacity);
  return with_kernel(qubits, gates, count, slots, error, error_capacity, [&](auto &kernel) {
    const auto text = kernel.to_quake();
    if (text.size() >= max_bytes)
      return failure(3, "Quake text exceeds byte budget including NUL", error, error_capacity);
    auto *copy = static_cast<char *>(std::malloc(text.size() + 1));
    if (!copy) return failure(2, "cannot allocate Quake text", error, error_capacity);
    std::memcpy(copy, text.c_str(), text.size() + 1);
    *output = copy;
    *length = text.size();
    return 0;
  });
}

extern "C" std::int32_t aether_cudaq_quake(std::uint32_t qubits,
    const AetherQuantumGate *gates, std::uint64_t count, std::uint64_t max_bytes,
    char **output, std::uint64_t *length, char *error, std::uint64_t error_capacity) noexcept {
  return export_kernel(qubits,gates,count,0,max_bytes,output,length,error,error_capacity);
}

extern "C" std::int32_t aether_cudaq_template_quake(std::uint32_t qubits,
    const AetherTemplateGate *gates, std::uint64_t count, std::uint32_t slots,
    std::uint64_t max_bytes, char **output, std::uint64_t *length,
    char *error, std::uint64_t error_capacity) noexcept {
  return export_kernel(qubits,gates,count,slots,max_bytes,output,length,error,error_capacity);
}

extern "C" void aether_cudaq_quake_free(char *text) noexcept { std::free(text); }
#endif
