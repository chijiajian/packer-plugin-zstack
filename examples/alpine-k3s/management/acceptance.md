# 管理镜像冷启动与克隆验收

本页定义 Cloud 隔离环境的验收输入和失败处理。检查脚本离线读取已归一化的证据，不连接平台，不代替取证。执行者必须检查采样来源、虚拟机归属、网络围栏和时钟关联。合成数据、隔离 KVM 或仅有就绪页面均不能作为 Cloud 验收结果。

## 候选制品

| 项目 | 锁定值 |
|---|---|
| 环境 | Cloud 5.7.0.33，授权的隔离测试项目，BIOS、x86_64、VirtIO、单网卡 DHCPv4 |
| 规格 | 4 vCPU、6144 MiB RAM，12 GiB 虚拟磁盘 |
| 管理镜像 | r2，独立 QCOW2，压缩后 554434560 字节 |
| SHA-256 | `f7946f2372937ad94adb9214b944c5327d467fe87f943a20c0296bb32d7da35d` |
| 物料清单 SHA-256 | `f1297f1581883074e0da9628b5108c23441613a9ab946df2db98312eca2bd6c4` |
| 栈 | Alpine 3.23，K3s v1.37.4+k3s1，cert-manager v1.21.3，CAPI、CABPK、KCP v1.15.1，ZStack Provider v0.1.0 |

以上为 [构建流程](checks/README.md)生成的候选输入。重新制镜须重新审查摘要、规格和脚本中的 PIN。管理包额外包含业务 CNI 和模板，不在管理集群部署业务网络。不要将压缩盘字节数、虚拟容量和首次启动后的文件系统占用混用。

## 三次检查

1. 核对授权、回收窗口和配额。检查 Packer 记录、制品散列、虚拟大小、无 backing 文件及未引导状态。记录从发起导入到平台镜像可用的耗时并核对归属。只允许通过受控图形控制台和明确批准的内部路径管理。启动前先在平台侧阻断 IPv4 和 IPv6 公网及未授权的转发、代理、镜像缓存和实例间访问。核对 DHCP、DNS、时钟、存储及必要的内网白名单。用同策略的隔离测试端验证允许的内网路径和管理员指定的双栈出站拒绝目标。无 IPv6 配置时也须核对 IPv6 围栏。不能只凭一次连接失败认定断网。
2. 从空白制品启动 A，不提供连接登记、额外缓存、SSH 密钥或业务引导数据。首次登录按 [控制台说明](checks/README.md)设置独立密码。在 A 就绪后，通过受信管理员在 default 命名空间创建专用的 `capz-clone-proof` ConfigMap 和 `capz-clone-connection` 合成 Secret，二者均用非敏感合成值并核对 API 分配的随机对象 UID，不给 Provider 引用。创建前确认无同名资源，重启 A 时使用原盘。三项身份必须保持一致，两个标记的对象身份和内容也须一致。保持 A 与新实例隔离，再从同一未启动制品创建 B。三项身份分别与 A 不同，两个标记在 B 均须确认为 NotFound。禁用从正在使用的盘创建活动副本。权限拒绝、API 超时或读取失败不能当作标记缺失。
3. 每次均重新核对本次启动的 `/run/capz-ready`、受信管理 API、镜像预载与控制器状态。确认控制器命名空间下的 `capz-registration` 不存在，所有命名空间的 ZStackCluster 数量为零。按授权清理测试标记、实例、测试卷、镜像、围栏和临时材料，或按已批准的后续用途保留指定对象。复核前后归属和差异。留存受控交接记录及到期清理安排，不要销毁共享网络、镜像或他人资源。无法确认恢复或保留授权时不得签收。

## 证据格式

在仓库外使用权限 0700 的受控目录，文件权限 0600。目录根部的 `evidence.json` 使用下列字段。示例中的耗时、身份和恢复状态只说明格式，不能当作证据。只允许已知字段。身份数组依次为 **A 与重启后 A 相同、A 与 B 相同**。在受控端比较 /etc/machine-id、公开 server CA 证书指纹、kube-system UID，不导出原值。标记数组按首次 A、重启 A、B 排列。前两位要求匹配原始标记，末位为是否存在。禁止采集连接明文、Secret 正文、密钥、令牌或 kubeconfig 作为输入。恢复值 `cleaned` 表示已核实回收，`retained` 表示有明确授权的保留。

```json
{
  "platform": "5.7.0.33", "artifact": "r2",
  "sha256": "f7946f2372937ad94adb9214b944c5327d467fe87f943a20c0296bb32d7da35d",
  "virtualBytes": 12884901888, "compressedBytes": 554434560,
  "importSeconds": 12.3, "vcpu": 4, "memoryMiB": 6144,
  "authorized": true, "pristine": true, "sameDiskReboot": true, "freshClone": true,
  "identity": {"machineID": [true,false], "serverCA": [true,false], "systemUID": [true,false]},
  "marker": [true,true,false], "connection": [true,true,false], "recovery": "cleaned"
}
```

分别在 `first/`、`reboot/`、`clone/` 保存三份文件。

- `events` 只含本次启动的原始阶段行，取自 /var/lib/capz-install/events 或串口的 capz 行。每行按 UTC、启动后整数秒、动作排列，例如 `2026-12-26T12:00:42Z 42 ok dns`。串口可保留 capz 前缀。保留本次启动的所有阶段和失败行。首次和克隆均应出现六个创建阶段，重启不得出现创建。失败后重试不能改写本次失败记录。
- `stats.tsv` 由平台侧约每 3 秒采集同一实例的 virsh domstats，按采集顺序写入无表头三列，空白分隔。第一列为同一时基的采样秒数，可含小数。第二列是累计 cpu.time 纳秒，第三列是 balloon.rss KiB。各次启动单独采集，从开机起至少覆盖 ready。按启动界限裁切，不能混入其他实例或启动轮次。相邻间隔及总时长覆盖误差允许两次采样周期。脚本能检查时长，不能证明首个采样对齐开机时刻。峰值核数取各段 CPU 时间差除以同段实际经过的纳秒数的最大值，包含虚拟机进程开销。RSS 取实测最大值。二者仅代表采样峰值，不表示瞬时极限或来宾应用实际占用。
- `facts.json` 保存以下计数和布尔结论。`diskUsedKiB` 取就绪时来宾 `df -Pk /` 的 Used 列。路由字段只指公网可达路径。必须结合启动前策略、来宾路由与反例、持续出站记录、K3s 和 containerd 导入记录及镜像清单，检查公网拉取成功数与必须依赖的公网资源数。缺少日志不能填零。示例为合成值。

```json
{
  "diskUsedKiB": 100, "noIPv4Route": true, "noIPv6Route": true,
  "fencedBeforeBoot": true, "internalReady": true, "egressAudited": true,
  "publicPulls": 0, "publicDependencies": 0, "registrationAbsent": true,
  "clusterCount": 0, "ready": true
}
```

## 离线复核

将两个脚本放在同一目录，使用 POSIX sh 和 Python 3.9 以上标准库。自检使用独立临时目录，不需要任何平台访问。

```sh
set -eu
umask 077
checks/clone-isolation.sh --self-test
checks/cold-start.sh "$EVIDENCE/first"
checks/clone-isolation.sh "$EVIDENCE" > "$REPORT.tmp"
mv "$REPORT.tmp" "$REPORT"
```

自检应看到合成正例通过和 14 项拒绝。自检中故意触发的 boot rejected 行是负例。正式复核退出码为零时，报告包含锁定版本和规格、各阶段耗时、峰值、磁盘占用、出口计数、身份隔离结论及恢复状态。退出码非零须保留脱敏失败原因，不得发布通过报告。可按缺件、样本不连续、权限或出口异常、阶段未通过、版本漂移、克隆复用、回收不明分开排查。脚本不证明原始取证真实性，也不验证业务节点、跨节点 CNI 或其他平台兼容性。
