"""Summarize locally archived TokenHub attempts without making API calls."""
from pathlib import Path
import hashlib
import json
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from experiment_results import ROOT, read, atomic, grading_error, reason

def report():
    matrix=read(Path(__file__).resolve().parents[1]/'experiment_matrix.json')
    marker=ROOT/'tokenhub-current'
    current=marker.read_text().strip() if marker.exists() else None
    entries=sorted(ROOT.glob('*/tokenhub-compat/*/*/*/*/*/*/metadata.json'),key=lambda p:p.parent.name)
    rows=['# TokenHub 单题兼容性验证','',matrix['instance_id']+' · SWERPG-Bench v1.3 · 4 vCPU / 8 GiB / 10 GiB · 每次限时 1800 秒','',
          '每个组合只列最近一次尝试，全部尝试的链接见下表。F2P、P2P 按通过 / 失败 / 未执行排列。耗时为秒，阶段列括号内为占比。费用按实例生命周期估算，不含模型和快照存储。Token 数量为接口返回的输入和输出累计值，含探测，缓存计数方式因模型而异。','',
          '| Agent | 模型 | 平台 | 状态 | F2P | P2P | 准备 | 解题 | 评分及清理 | 总耗时 | 输入 / 输出 Token | 实例 USD |',
          '|---|---|---|---|---|---|---|---|---|---|---|---|']
    charges=read(ROOT/'tokenhub-daytona-usage.json')
    if charges:
        rows[4]+=' Daytona 如有完整用量记录，使用[平台费用](tokenhub-daytona-usage.json)替代估算。'
    runs=[]
    for p in entries:
        m=read(p)
        if m.get('provider')!='TokenHub' or m.get('series')!=current:continue
        day=charges.get(m['run_id'],{})
        if day and set(day)==set(m.get('instance_ids',{})):
            m['sandbox_cost_usd']=round(sum(row['price'] for group in day.values() for row in group),7)
        d=p.parent
        status=d.relative_to(ROOT).parts[0]
        if status=='completed':
            assert not grading_error(d),d
            status='解题成功' if m['gt_passed'] else '未解出'
        if status=='running':
            status='运行中'
        else:
            for name,digest in m.get('sha256',{}).items():
                assert hashlib.sha256((d/name).read_bytes()).hexdigest()==digest,name
        if status=='incomplete':
            status='用户停止' if m.get('attempt_exit_code')==130 and m['model'] in matrix.get('skip_models',[]) else '中止 · '+reason(d,m)
        runs.append((d,m,status))
    if current:
        rows[2]+=' · 批次 '+current
        rows[4]=rows[4].replace('每个组合','每个平台的每个组合')
    for platform in (('daytona','e2b','docker') if current else (None,)):
        for model,agents in matrix['models'].items():
            for agent in agents:
                matching=[r for r in runs if r[1]['model']==model and r[1]['agent_cli']==agent and (not platform or r[1]['platform']==platform)]
                if not matching and model in matrix.get('skip_models',[]):
                    rows.append(f'| {agent} | {model} | {platform} | 用户跳过 |'+' — |'*8)
                    continue
                if not matching:
                    rows.append(f'| {agent} | {model} | {platform or "—"} | 待运行 |'+' — |'*8)
                    continue
                d,m,status=matching[-1]
                def counts(k):
                    return '/'.join(str(m[k][v]) for v in ['pass','fail','unexecuted']) if k in m else '—'
                def stage(k):
                    v=m.get('stages',{}).get(k)
                    return f"{v['seconds']:.1f} ({v['percent']:.1f}%)" if v else '—'
                usage=m.get('usage',{})
                rows.append('| '+' | '.join(map(str,[m['agent'],model,m['platform'],status,counts('f2p'),counts('p2p'),
                    stage('preparation'),stage('agent'),stage('grading_and_cleanup'),m.get('total_seconds','—'),
                    str(usage.get('input_tokens','—'))+' / '+str(usage.get('output_tokens','—')),m.get('sandbox_cost_usd','—')]))+' |')
    rows+=['','## 全部尝试','','| 组合 | 状态 | 资源清理 | 证据 |','|---|---|---|---|']
    totals={}
    for d,m,status in runs:
        if m.get('sandbox_cost_usd') is not None:
            totals[m['platform']]=totals.get(m['platform'],0)+m['sandbox_cost_usd']
        links=' · '.join(f'[{label}]({(d/f).relative_to(ROOT)})' for label,f in [('配置','metadata.json'),('准备','setup.log'),('运行','solve.log'),('调用','api.jsonl'),('轨迹','agent.jsonl'),('补丁','agent.patch'),('测试','tests.log'),('评分','results.json')] if (d/f).exists())
        rows.append(f"| {m['agent_cli']} · {m['model']} | {status} | {m.get('cleanup','—')} | {links} |")
    rows+=['','全部已记录尝试的实例费用合计（含中止）为 '+', '.join(f'{k} ${v:.5f}' for k,v in totals.items())+'。']
    report_text='\n'.join(rows)+'\n'
    atomic(ROOT/'tokenhub.md',report_text)

if __name__=='__main__':
    report()
