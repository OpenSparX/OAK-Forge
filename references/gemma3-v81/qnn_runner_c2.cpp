// B-only persistent-per-invocation QNN HTP runner. No CPU decoder/lm_head.
#include <QnnInterface.h>
#include <HTP/QnnHtpDevice.h>
#include <HTP/QnnHtpGraph.h>
#include <System/QnnSystemInterface.h>
#include <dlfcn.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/resource.h>
#include <fcntl.h>
#include <unistd.h>
#include <time.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

#define TF(t,f) ((t).version==QNN_TENSOR_VERSION_1?(t).v1.f:(t).v2.f)
static uint64_t ns(){timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return uint64_t(t.tv_sec)*1000000000ull+t.tv_nsec;}
static void ok(Qnn_ErrorHandle_t e,const char* s){if(e)throw std::runtime_error(std::string(s)+" QNN="+std::to_string(e));}
static void logcb(const char* fmt,QnnLog_Level_t level,uint64_t stamp,va_list args){(void)level;(void)stamp;vfprintf(stderr,fmt,args);fputc('\n',stderr);}
struct Mapped{int fd;size_t size;void* p;Mapped(const std::string& f){fd=open(f.c_str(),O_RDONLY);if(fd<0)throw std::runtime_error("open "+f);struct stat st;fstat(fd,&st);size=st.st_size;p=mmap(nullptr,size,PROT_READ,MAP_PRIVATE,fd,0);if(p==MAP_FAILED)throw std::runtime_error("mmap "+f);}~Mapped(){munmap(p,size);close(fd);}};
static size_t count(Qnn_Tensor_t& t){size_t n=1;for(uint32_t i=0;i<TF(t,rank);i++)n*=TF(t,dimensions)[i];return n;}
static size_t width(Qnn_Tensor_t& t){switch(TF(t,dataType)){case QNN_DATATYPE_FLOAT_32:case QNN_DATATYPE_INT_32:return 4;case QNN_DATATYPE_FLOAT_16:case QNN_DATATYPE_UFIXED_POINT_16:case QNN_DATATYPE_SFIXED_POINT_16:return 2;case QNN_DATATYPE_UFIXED_POINT_8:case QNN_DATATYPE_SFIXED_POINT_8:return 1;default:throw std::runtime_error("unsupported tensor dtype");}}
static float half(uint16_t h){uint32_t s=uint32_t(h&0x8000)<<16,e=(h>>10)&31,m=h&1023,u;if(e==0){if(m==0)u=s;else {int ex=-14;while(!(m&1024)){m<<=1;ex--;}m&=1023;u=s|uint32_t(ex+127)<<23|m<<13;}}else if(e==31)u=s|0x7f800000|m<<13;else u=s|(e+112)<<23|m<<13;float f;memcpy(&f,&u,4);return f;}
static Qnn_ScaleOffset_t scale(Qnn_Tensor_t& t){auto q=TF(t,quantizeParams);if(q.quantizationEncoding!=QNN_QUANTIZATION_ENCODING_SCALE_OFFSET)throw std::runtime_error("I/O quantization must be per tensor");return q.scaleOffsetEncoding;}
static void encode(Qnn_Tensor_t& t,const std::vector<float>& x){if(x.size()!=count(t))throw std::runtime_error("input size "+std::string(TF(t,name)));void* p=TF(t,clientBuf).data;auto d=TF(t,dataType);if(d==QNN_DATATYPE_FLOAT_32){memcpy(p,x.data(),x.size()*4);return;}auto q=scale(t);for(size_t i=0;i<x.size();i++){double v=std::nearbyint(double(x[i])/q.scale)-q.offset;switch(d){case QNN_DATATYPE_UFIXED_POINT_16:((uint16_t*)p)[i]=(uint16_t)std::clamp(v,0.,65535.);break;case QNN_DATATYPE_UFIXED_POINT_8:((uint8_t*)p)[i]=(uint8_t)std::clamp(v,0.,255.);break;case QNN_DATATYPE_SFIXED_POINT_16:((int16_t*)p)[i]=(int16_t)std::clamp(v,-32768.,32767.);break;default:throw std::runtime_error("unsupported input dtype");}}}
static std::vector<float> decode(Qnn_Tensor_t& t){size_t n=count(t);std::vector<float> x(n);void* p=TF(t,clientBuf).data;auto d=TF(t,dataType);if(d==QNN_DATATYPE_FLOAT_32){memcpy(x.data(),p,n*4);return x;}auto q=scale(t);for(size_t i=0;i<n;i++){int v;switch(d){case QNN_DATATYPE_UFIXED_POINT_16:v=((uint16_t*)p)[i];break;case QNN_DATATYPE_UFIXED_POINT_8:v=((uint8_t*)p)[i];break;case QNN_DATATYPE_SFIXED_POINT_16:v=((int16_t*)p)[i];break;default:throw std::runtime_error("unsupported output dtype");}x[i]=(v+q.offset)*q.scale;}return x;}
struct Graph{std::string name;Qnn_GraphHandle_t handle;int seq;std::vector<Qnn_Tensor_t> in,out;std::vector<std::unique_ptr<uint8_t[]>> buffers;void tensors(Qnn_Tensor_t* a,int n,std::vector<Qnn_Tensor_t>& dst){for(int i=0;i<n;i++){dst.push_back(a[i]);auto& t=dst.back();size_t bytes=count(t)*width(t);buffers.emplace_back(new uint8_t[bytes]);TF(t,memType)=QNN_TENSORMEMTYPE_RAW;TF(t,clientBuf)={buffers.back().get(),(uint32_t)bytes};if(std::string(TF(t,name))=="inputs_embeds"){auto dims=TF(t,dimensions);seq=dims[1]==1152?dims[3]:dims[2];}}}};
// Per-client vote only. Destroying the nonzero ID removes only this client's vote.
struct PowerClient {
 QnnHtpDevice_PerfInfrastructure_t perf=QNN_HTP_DEVICE_PERF_INFRASTRUCTURE_INIT;
 uint32_t id=0;bool live=false;
 void start(QNN_INTERFACE_VER_TYPE& q) {
  QnnDevice_Infrastructure_t infra=nullptr;
  ok(q.deviceGetInfrastructure(&infra),"deviceGetInfrastructure");
  auto* h=(QnnHtpDevice_Infrastructure_t*)infra;
  if(!h||h->infraType!=QNN_HTP_DEVICE_INFRASTRUCTURE_TYPE_PERF)throw std::runtime_error("missing HTP perf infrastructure");
  perf=h->perfInfra;ok(perf.createPowerConfigId(0,0,&id),"createPowerConfigId");
  if(!id)throw std::runtime_error("zero power client ID rejected");live=true;
  QnnHtpPerfInfrastructure_PowerConfig_t dc=QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIG_INIT;
  dc.option=QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIGOPTION_DCVS_V3;
  auto& d=dc.dcvsV3Config;d.contextId=id;d.setDcvsEnable=1;d.dcvsEnable=0;
  d.powerMode=QNN_HTP_PERF_INFRASTRUCTURE_POWERMODE_PERFORMANCE_MODE;
  d.setSleepLatency=1;d.sleepLatency=40;d.setSleepDisable=1;d.sleepDisable=1;
  d.setBusParams=1;d.busVoltageCornerMin=d.busVoltageCornerTarget=d.busVoltageCornerMax=DCVS_VOLTAGE_VCORNER_MAX_VOLTAGE_CORNER;
  d.setCoreParams=1;d.coreVoltageCornerMin=d.coreVoltageCornerTarget=d.coreVoltageCornerMax=DCVS_VOLTAGE_VCORNER_MAX_VOLTAGE_CORNER;
  QnnHtpPerfInfrastructure_PowerConfig_t rpc=QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIG_INIT;
  rpc.option=QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIGOPTION_RPC_CONTROL_LATENCY;rpc.rpcControlLatencyConfig=100;
  const QnnHtpPerfInfrastructure_PowerConfig_t* cfg[]={&dc,&rpc,nullptr};
  ok(perf.setPowerConfig(id,cfg),"setPowerConfig Burst");
  std::cerr<<"HTP_PER_CLIENT_BURST id="<<id<<" hvx_threads=8 rpc_control_latency_us=100\n";
 }
 void stop(){if(live){auto rc=perf.destroyPowerConfigId(id);std::cerr<<"HTP_POWER_CLIENT_DESTROY id="<<id<<" rc="<<rc<<"\n";live=false;}}
 ~PowerClient(){stop();}
};
struct Engine{
 QNN_INTERFACE_VER_TYPE q;PowerClient power;QNN_SYSTEM_INTERFACE_VER_TYPE sys;Qnn_BackendHandle_t backend=nullptr;Qnn_DeviceHandle_t device=nullptr;Qnn_ContextHandle_t context=nullptr;Qnn_LogHandle_t logger=nullptr;Qnn_ProfileHandle_t profile=nullptr;QnnSystemContext_Handle_t system=nullptr;std::vector<Graph> graphs;std::unique_ptr<Mapped> binary;uint64_t lastExecuteStart=0,lastExecuteEnd=0;
 Engine(const std::string& path){
  void* lib=dlopen("libQnnHtp.so",RTLD_NOW|RTLD_LOCAL);if(!lib)throw std::runtime_error(dlerror());using Get=Qnn_ErrorHandle_t(*)(const QnnInterface_t***,uint32_t*);auto get=(Get)dlsym(lib,"QnnInterface_getProviders");const QnnInterface_t** pp=nullptr;uint32_t n=0;ok(get(&pp,&n),"providers");bool found=false;for(uint32_t i=0;i<n;i++)if(pp[i]->apiVersion.coreApiVersion.major==QNN_API_VERSION_MAJOR){q=pp[i]->QNN_INTERFACE_VER_NAME;found=true;break;}if(!found)throw std::runtime_error("no compatible HTP provider");
  void* sl=dlopen("libQnnSystem.so",RTLD_NOW|RTLD_LOCAL);if(!sl)throw std::runtime_error(dlerror());using SG=Qnn_ErrorHandle_t(*)(const QnnSystemInterface_t***,uint32_t*);auto sg=(SG)dlsym(sl,"QnnSystemInterface_getProviders");const QnnSystemInterface_t** sp=nullptr;n=0;ok(sg(&sp,&n),"system providers");sys=sp[0]->QNN_SYSTEM_INTERFACE_VER_NAME;
  ok(q.logCreate(logcb,QNN_LOG_LEVEL_INFO,&logger),"logCreate");ok(q.backendCreate(logger,nullptr,&backend),"backendCreate");if(q.deviceCreate)ok(q.deviceCreate(logger,nullptr,&device),"deviceCreate");power.start(q);if(getenv("B_PROFILE_DETAILED"))ok(q.profileCreate(backend,QNN_PROFILE_LEVEL_DETAILED,&profile),"profileCreate detailed audit");
  binary.reset(new Mapped(path));ok(sys.systemContextCreate(&system),"systemCreate");const QnnSystemContext_BinaryInfo_t* info=nullptr;Qnn_ContextBinarySize_t sz=0;ok(sys.systemContextGetBinaryInfo(system,binary->p,binary->size,&info,&sz),"binaryInfo");QnnSystemContext_GraphInfo_t* gi=nullptr;uint32_t ng=0;
  if(info->version==QNN_SYSTEM_CONTEXT_BINARY_INFO_VERSION_1){ng=info->contextBinaryInfoV1.numGraphs;gi=info->contextBinaryInfoV1.graphs;}else if(info->version==QNN_SYSTEM_CONTEXT_BINARY_INFO_VERSION_2){ng=info->contextBinaryInfoV2.numGraphs;gi=info->contextBinaryInfoV2.graphs;}else if(info->version==QNN_SYSTEM_CONTEXT_BINARY_INFO_VERSION_3){ng=info->contextBinaryInfoV3.numGraphs;gi=info->contextBinaryInfoV3.graphs;}else throw std::runtime_error("unknown context info version");
  ok(q.contextCreateFromBinary(backend,device,nullptr,binary->p,binary->size,&context,profile),"contextCreateFromBinary");graphs.reserve(ng);
  for(uint32_t i=0;i<ng;i++){Graph g;Qnn_Tensor_t* in;Qnn_Tensor_t* out;uint32_t ni,no;if(gi[i].version==QNN_SYSTEM_CONTEXT_GRAPH_INFO_VERSION_1){auto& v=gi[i].graphInfoV1;g.name=v.graphName;in=v.graphInputs;out=v.graphOutputs;ni=v.numGraphInputs;no=v.numGraphOutputs;}else if(gi[i].version==QNN_SYSTEM_CONTEXT_GRAPH_INFO_VERSION_2){auto& v=gi[i].graphInfoV2;g.name=v.graphName;in=v.graphInputs;out=v.graphOutputs;ni=v.numGraphInputs;no=v.numGraphOutputs;}else {auto& v=gi[i].graphInfoV3;g.name=v.graphName;in=v.graphInputs;out=v.graphOutputs;ni=v.numGraphInputs;no=v.numGraphOutputs;}g.in.reserve(ni);g.out.reserve(no);g.tensors(in,ni,g.in);g.tensors(out,no,g.out);ok(q.graphRetrieve(context,g.name.c_str(),&g.handle),"graphRetrieve");
  QnnHtpGraph_CustomConfig_t hc=QNN_HTP_GRAPH_CUSTOM_CONFIG_INIT;hc.option=QNN_HTP_GRAPH_CONFIG_OPTION_NUM_HVX_THREADS;hc.numHvxThreads=8;
  QnnGraph_Config_t gc=QNN_GRAPH_CONFIG_INIT;gc.option=QNN_GRAPH_CONFIG_OPTION_CUSTOM;gc.customConfig=&hc;const QnnGraph_Config_t* gcp[]={&gc,nullptr};
  ok(q.graphSetConfig(g.handle,gcp),"graphSetConfig hvx8");std::cerr<<"HTP_GRAPH name="<<g.name<<" seq="<<g.seq<<" inputs="<<ni<<" outputs="<<no<<"\n";graphs.push_back(std::move(g));}
  // The SDK has consumed the context binary; keep the map alive until unload to
  // preserve its documented buffer lifetime, without copying it into userspace.
 }
 Graph& graph(int seq){for(auto& g:graphs)if(g.seq==seq)return g;throw std::runtime_error("no AR"+std::to_string(seq));}
 void execute(Graph& g){lastExecuteStart=ns();ok(q.graphExecute(g.handle,g.in.data(),g.in.size(),g.out.data(),g.out.size(),profile,nullptr),"HTP graphExecute");lastExecuteEnd=ns();}
 void dumpProfile(const std::string& path){std::ofstream f(path);if(!profile){f<<"profiling_disabled_for_performance\n";return;}const QnnProfile_EventId_t* events=nullptr;uint32_t n=0;if(!q.profileGetEvents(profile,&events,&n))for(uint32_t i=0;i<n;i++)dumpEvent(f,events[i],0);}
 void dumpEvent(std::ofstream& f,QnnProfile_EventId_t id,int depth){QnnProfile_EventData_t d=QNN_PROFILE_EVENT_DATA_INIT;if(!q.profileGetEventData(id,&d))f<<depth<<"\t"<<d.type<<"\t"<<d.unit<<"\t"<<d.value<<"\t"<<(d.identifier?d.identifier:"")<<"\n";const QnnProfile_EventId_t* sub=nullptr;uint32_t n=0;if(!q.profileGetSubEvents(id,&sub,&n))for(uint32_t i=0;i<n;i++)dumpEvent(f,sub[i],depth+1);}
 ~Engine(){if(context)q.contextFree(context,profile);if(profile)q.profileFree(profile);power.stop();if(device)q.deviceFree(device);if(backend)q.backendFree(backend);if(logger)q.logFree(logger);if(system)sys.systemContextFree(system);}
};
struct State{std::vector<std::vector<float>> keys,values;int pos=0,lastSeq=0;State():keys(26),values(26){} };
static void put(Qnn_Tensor_t& t,size_t i,float f){void* p=TF(t,clientBuf).data;auto d=TF(t,dataType);if(d==QNN_DATATYPE_FLOAT_32){((float*)p)[i]=f;return;}auto q=scale(t);double v=std::nearbyint(double(f)/q.scale)-q.offset;if(d==QNN_DATATYPE_UFIXED_POINT_16)((uint16_t*)p)[i]=(uint16_t)std::clamp(v,0.,65535.);else if(d==QNN_DATATYPE_UFIXED_POINT_8)((uint8_t*)p)[i]=(uint8_t)std::clamp(v,0.,255.);else if(d==QNN_DATATYPE_SFIXED_POINT_16)((int16_t*)p)[i]=(int16_t)std::clamp(v,-32768.,32767.);else throw std::runtime_error("unsupported raw cache dtype");}
static void appendRaw(Qnn_Tensor_t& t,const std::vector<float>& x,int seq,bool key){size_t w=width(t);int old=count(t)/256;auto* p=(uint8_t*)TF(t,clientBuf).data;if(key){for(int h=0;h<256;h++){memmove(p+h*old*w,p+(h*old+seq)*w,(old-seq)*w);for(int j=0;j<seq;j++)put(t,h*old+old-seq+j,x[h*seq+j]);}}else {memmove(p,p+seq*256*w,(old-seq)*256*w);for(int j=0;j<seq*256;j++)put(t,(old-seq)*256+j,x[j]);}}
static std::vector<uint32_t> tokens(const std::string& path){std::ifstream f(path,std::ios::binary);f.seekg(0,std::ios::end);size_t n=f.tellg();f.seekg(0);if(n%4)throw std::runtime_error("invalid tokens bytes");std::vector<uint32_t>x(n/4);f.read((char*)x.data(),n);return x;}
static std::vector<float> step(Engine& e,Mapped& embeddings,State& st,const uint32_t* ids,int seq){
 Graph& g=e.graph(seq);int old=1024-seq;
 for(auto& t:g.in){std::string name=TF(t,name);if(st.lastSeq==seq&&(name.find("past_key_")==0||name.find("past_value_")==0))continue;std::vector<float>x(count(t),0.f);
  if(name=="inputs_embeds"){auto* lut=(uint16_t*)embeddings.p;bool ch=TF(t,dimensions)[1]==1152;for(int s=0;s<seq;s++){if(ids[s]>=262144)throw std::runtime_error("token out of vocab");for(int h=0;h<1152;h++){float v=half(lut[size_t(ids[s])*1152+h])*std::sqrt(1152.f);x[ch?h*seq+s:s*1152+h]=v;}}}
  else if(name=="cos_global"||name=="sin_global"||name=="cos_local"||name=="sin_local"){double base=name.find("local")!=std::string::npos?10000.:1000000.;bool sine=name.find("sin")==0;for(int s=0;s<seq;s++)for(int h=0;h<128;h++){double a=(st.pos+s)*std::pow(base,-2.*h/256.);x[s*128+h]=sine?std::sin(a):std::cos(a);}}
  else if(name=="mask_global"||name=="mask_local"){int window=name=="mask_local"?512:1024;for(int s=0;s<seq;s++)for(int j=0;j<1024;j++){int key=st.pos-old+j,query=st.pos+s;x[s*1024+j]=(key>=0&&key<=query&&key>query-window)?0.f:-100.f;}}
  else if(name.find("past_key_")==0){int l=std::stoi(name.substr(9));int have=st.keys[l].size()/256,n=std::min(have,old);for(int h=0;h<256;h++)for(int j=0;j<n;j++)x[h*old+old-n+j]=st.keys[l][h*have+have-n+j];}
  else if(name.find("past_value_")==0){int l=std::stoi(name.substr(11));int have=st.values[l].size()/256,n=std::min(have,old);if(n)memcpy(x.data()+(old-n)*256,st.values[l].data()+(have-n)*256,n*256*4);}
  else throw std::runtime_error("unknown input "+name);
  encode(t,x);
 }
 e.execute(g);std::vector<float> logits;
 for(auto& t:g.out){std::string name=TF(t,name);auto x=decode(t);if(name=="logits")logits=std::move(x);else if(name.find("new_key_")==0){int l=std::stoi(name.substr(8)),have=st.keys[l].size()/256,keep=std::min(have,1023-seq);std::vector<float> next(256*(keep+seq));for(int h=0;h<256;h++){if(keep)memcpy(next.data()+h*(keep+seq),st.keys[l].data()+h*have+have-keep,keep*4);memcpy(next.data()+h*(keep+seq)+keep,x.data()+h*seq,seq*4);}st.keys[l]=std::move(next);}else if(name.find("new_value_")==0){int l=std::stoi(name.substr(10)),have=st.values[l].size()/256,keep=std::min(have,1023-seq);std::vector<float>next((keep+seq)*256);if(keep)memcpy(next.data(),st.values[l].data()+(have-keep)*256,keep*256*4);memcpy(next.data()+keep*256,x.data(),seq*256*4);st.values[l]=std::move(next);}else throw std::runtime_error("unknown output "+name);}
 // Preserve each input cache's own quantization and update only new entries.
 // This avoids requantizing ~13M cached values on every decode token. On an AR
 // change, the float state above re-encodes once into the new graph's contract.
 for(auto& t:g.in){std::string name=TF(t,name);if(name.find("past_key_")==0){int l=std::stoi(name.substr(9));for(auto& o:g.out)if(std::string(TF(o,name))=="new_key_"+std::to_string(l)){appendRaw(t,decode(o),seq,true);break;}}else if(name.find("past_value_")==0){int l=std::stoi(name.substr(11));for(auto& o:g.out)if(std::string(TF(o,name))=="new_value_"+std::to_string(l)){appendRaw(t,decode(o),seq,false);break;}}}
 st.pos+=seq;st.lastSeq=seq;if(logits.size()!=262144)throw std::runtime_error("full-vocab logits missing");return logits;
}
int main(int argc,char** argv){try{
 if(argc!=11){std::cerr<<"usage: runner model.bin embedding.fp16 input.u32 forced.u32 out_dir mode max_new repeat ignore_eos segment_lengths.u32\n";return 2;}
 std::string out=argv[5],mode=argv[6];auto prefix=tokens(argv[3]),forced=tokens(argv[4]);int maxnew=std::stoi(argv[7]),repeat=std::stoi(argv[8]);bool ignore=std::stoi(argv[9]);if(prefix.empty()||prefix.size()+maxnew>1024)throw std::runtime_error("context_limit rejected before execution");
 uint64_t initStart=ns();Engine e(argv[1]);Mapped emb(argv[2]);uint64_t initEnd=ns();std::ofstream meta(out+"/measurements.json");meta<<"{\"native_pid\":"<<getpid()<<",\"init_start_ns\":"<<initStart<<",\"init_end_ns\":"<<initEnd<<",\"measurements\":[";
 auto segments=tokens(argv[10]);if(segments.empty())segments.push_back(prefix.size());size_t total=0;for(auto len:segments)total+=len;if(total!=prefix.size())throw std::runtime_error("segment lengths mismatch");
 for(int run=0;run<repeat;run++){State state;uint64_t start=(run==0&&repeat==1)?initStart:ns();uint64_t prefillStart=0,prefillEnd=0;size_t pos=0;std::vector<int> prefillChunks;std::vector<float> logits;for(auto len:segments){size_t end=pos+len;while(pos<end){int chunk=(end-pos>=32)?32:1;logits=step(e,emb,state,prefix.data()+pos,chunk);prefillChunks.push_back(chunk);if(pos==0)prefillStart=e.lastExecuteStart;prefillEnd=e.lastExecuteEnd;pos+=chunk;}}
 std::ofstream raw(out+"/logits.raw",std::ios::binary);std::vector<uint32_t> generated;std::vector<uint64_t> events;
 for(int i=0;i<maxnew;i++){if(mode=="numeric")raw.write((char*)logits.data(),logits.size()*4);uint32_t token=mode=="numeric"?forced.at(i):std::max_element(logits.begin(),logits.end())-logits.begin();generated.push_back(token);events.push_back(ns());if(mode!="numeric"&&!ignore&&(token==1||token==106))break;if(i+1<maxnew)logits=step(e,emb,state,&token,1);}
 struct rusage usage;getrusage(RUSAGE_SELF,&usage);if(run)meta<<",";meta<<"{\"prefill_chunks\":[";for(size_t j=0;j<prefillChunks.size();j++){if(j)meta<<",";meta<<prefillChunks[j];}meta<<"],\"input_segment_lengths\":[";for(size_t j=0;j<segments.size();j++){if(j)meta<<",";meta<<segments[j];}meta<<"],\"native_pid\":"<<getpid()<<",\"request_start_ns\":"<<start<<",\"prefill_start_ns\":"<<prefillStart<<",\"prefill_end_ns\":"<<prefillEnd<<",\"reset_kv_confirmed\":true,\"child_pids\":[],\"peak_process_tree_rss_bytes\":"<<uint64_t(usage.ru_maxrss)*1024<<",\"output_ids\":[";for(size_t i=0;i<generated.size();i++){if(i)meta<<",";meta<<generated[i];}meta<<"],\"token_events_ns\":[";for(size_t i=0;i<events.size();i++){if(i)meta<<",";meta<<events[i];}meta<<"]}";meta.flush();}
 meta<<"]}";meta.close();e.dumpProfile(out+"/htp-profile.tsv");return 0;
 }catch(const std::exception& e){std::cerr<<"B_RUNNER_ERROR "<<e.what()<<"\n";return 1;}}
