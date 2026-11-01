// Calls the frozen native's actual F32 encode/decode/appendRaw routines on CPU.
#define main unused_frozen_native_main
#include "qnn_runner_c2.cpp"
#undef main
#include <array>

struct TaggedBuffers {
 std::vector<float> k,v;std::array<uint32_t,3> kd,vd;Qnn_Tensor_t kt=QNN_TENSOR_INIT,vt=QNN_TENSOR_INIT;
 TaggedBuffers(int seq):k(256*(1024-seq),777.f),v(256*(1024-seq),777.f),kd{1,256,uint32_t(1024-seq)},vd{1,uint32_t(1024-seq),256}{
  kt.version=vt.version=QNN_TENSOR_VERSION_1;
  kt.v1.name="past_key_0";vt.v1.name="past_value_0";kt.v1.rank=vt.v1.rank=3;
  kt.v1.dimensions=kd.data();vt.v1.dimensions=vd.data();kt.v1.dataType=vt.v1.dataType=QNN_DATATYPE_FLOAT_32;
  kt.v1.memType=vt.v1.memType=QNN_TENSORMEMTYPE_RAW;kt.v1.clientBuf={k.data(),uint32_t(k.size()*4)};vt.v1.clientBuf={v.data(),uint32_t(v.size()*4)};
 }
};
static float tag(int h,int pos,bool key){float f=float(1+h*2048+pos);return key?f:-f;}
static void checkRaw(TaggedBuffers& b,int seq,int pos){
 int old=1024-seq,n=std::min(pos,old);
 for(int h=0;h<256;h++)for(int j=0;j<old;j++){
  float k=j<old-n?0.f:tag(h,pos-n+j-(old-n),true);
  float v=j<old-n?0.f:tag(h,pos-n+j-(old-n),false);
  if(b.k[h*old+j]!=k||b.v[j*256+h]!=v)throw std::runtime_error("tagged raw layout mismatch pos="+std::to_string(pos));
 }
}
static void tagStep(State& st,TaggedBuffers& b,int seq){
 int old=1024-seq,have=st.keys[0].size()/256;
 if(st.lastSeq!=seq){
  int n=std::min(have,old);std::vector<float> k(256*old),v(256*old);
  for(int h=0;h<256;h++)for(int j=0;j<n;j++)k[h*old+old-n+j]=st.keys[0][h*have+have-n+j];
  if(n)memcpy(v.data()+(old-n)*256,st.values[0].data()+(have-n)*256,n*256*4);
  encode(b.kt,k);encode(b.vt,v);
 }
 checkRaw(b,seq,st.pos);
 std::vector<float> nk(256*seq),nv(256*seq);
 for(int h=0;h<256;h++)for(int j=0;j<seq;j++){nk[h*seq+j]=tag(h,st.pos+j,true);nv[j*256+h]=tag(h,st.pos+j,false);}
 int keep=std::min(have,1023-seq);std::vector<float> nextk(256*(keep+seq)),nextv(256*(keep+seq));
 for(int h=0;h<256;h++){if(keep)memcpy(nextk.data()+h*(keep+seq),st.keys[0].data()+h*have+have-keep,keep*4);memcpy(nextk.data()+h*(keep+seq)+keep,nk.data()+h*seq,seq*4);}
 if(keep)memcpy(nextv.data(),st.values[0].data()+(have-keep)*256,keep*256*4);memcpy(nextv.data()+keep*256,nv.data(),seq*256*4);
 st.keys[0]=std::move(nextk);st.values[0]=std::move(nextv);
 appendRaw(b.kt,nk,seq,true);appendRaw(b.vt,nv,seq,false);st.pos+=seq;st.lastSeq=seq;
 checkRaw(b,seq,st.pos);
 have=st.keys[0].size()/256;
 for(int h=0;h<256;h++)for(int j=0;j<have;j++)if(st.keys[0][h*have+j]!=tag(h,st.pos-have+j,true)||st.values[0][j*256+h]!=tag(h,st.pos-have+j,false))throw std::runtime_error("tagged State mismatch");
}
int main(){try{
 std::vector<std::vector<int>> plans={{31},{1,30},{32},{1,31},{33},{20,13},{65},{31,1,33},{128},{20,45,63},{129},{1,63,65},{511},{20,245,246},{512},{31,225,256},{513},{20,245,248},{625},{20,245,360},{627},{33,224,370},{1008},{31,481,496},{626},{20,245,361}};
 size_t calls=0;
 for(auto& segments:plans)for(bool ar1:{false,true}){
  State st;TaggedBuffers one(1),many(32);int pos=0;
  for(int len:segments){int end=pos+len;while(pos<end){int seq=(!ar1&&end-pos>=32)?32:1;tagStep(st,seq==32?many:one,seq);pos+=seq;calls++;}}
  for(int j=0;j<15;j++){tagStep(st,one,1);calls++;}
 }
 std::cout<<"{\"passed\":true,\"plans\":"<<plans.size()<<",\"policies\":2,\"heads_checked\":256,\"actual_frozen_appendRaw_used\":true,\"step_checks\":"<<calls<<",\"scope\":\"host index/layout model only; not NPU numerical proof\"}\n";
 return 0;
 }catch(const std::exception& e){std::cerr<<e.what()<<"\n";return 1;}}
