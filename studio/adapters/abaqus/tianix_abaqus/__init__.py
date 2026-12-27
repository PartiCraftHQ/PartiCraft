import json
from pathlib import Path, PurePosixPath
from tianix_fem import CAPABILITIES, abaqus_input, prepare_abaqus_deck, prepare_model
from tianix_fem.discovery import discover

class AbaqusAdapter:
    id='abaqus'
    label='Abaqus'
    capabilities={**CAPABILITIES,
                  'input_profiles':['fem-solid/v1', 'abaqus-deck/v1'],
                  # The typed compatibility profile is intentionally narrow,
                  # but it must not describe the open Abaqus deck as
                  # Standard-only.  The installed Abaqus release and license
                  # remain authoritative for every keyword/module in the deck.
                  'analyses':['open-keyword-deck'],
                  'modules':['declared-by-installed-abaqus'],
                  'result_reader':'Abaqus Python ODB',
                  'preprocessing': {
                      'keyword_mode': 'open',
                      'default_agent_tool': 'create_abaqus_input',
                      'typed_compatibility_tool': 'create_fem_model',
                      'keyword_reference': 'Abaqus Keywords Reference',
                      'preserves_unknown_keywords': True,
                      'supports_ordered_blocks': True,
                      'validates_include_closure': True,
                      'open_deck_all_keywords': True,
                      'typed_compatibility_limits_are_profile_specific': True,
                      'semantic_authority': 'installed-abaqus',
                  },
                  'profile_capabilities': {
                      'fem-solid/v1': {
                          'analyses':['linear_static'],
                          'limitations':['兼容档案，仅支持小变形线弹性静力实体。'],
                      },
                      'abaqus-deck/v1': {
                          'analyses':'all analyses accepted by the installed Abaqus version and license',
                          'modules':'all modules accepted by the installed Abaqus version and license',
                          'keyword_policy':'no Tianix keyword whitelist',
                          'supports_all_manual_keywords': True,
                          'typed_limits_apply': False,
                          'input_limits': 'transport/path safety only; solver semantics and model size are decided by installed Abaqus and license',
                      },
                  },
                  'limitations':['fem-solid/v1 是兼容用的窄模型；abaqus-deck/v1 不按固定物理字段过滤关键字，最终语义由本机 Abaqus 版本检查。']}
    def discover(self, paths): return discover(self.id, paths)
    @staticmethod
    def _command(installation, directory, *options):
        command=[installation.executable, 'job=model', 'input=model.inp', *options]
        try:
            prepared=json.loads((directory/'prepared.json').read_text(encoding='utf8'))
            subroutine=(prepared.get('parameters') or {}).get('user_subroutine')
        except (OSError, ValueError):
            subroutine=None
        if subroutine:
            source=(directory/str(subroutine)).resolve()
            if not source.is_file() or not source.is_relative_to(directory.resolve()):
                raise ValueError('Abaqus 用户子程序必须是当前作业目录中的已提供资产')
            command.append(f'user={str(subroutine).replace(chr(92), "/")}')
        return command
    def prepare(self, source, directory):
        if source.get('schema_version') == 'abaqus-deck/v1':
            model = prepare_abaqus_deck(source)
            (directory/'model.inp').write_text(model['deck_text'], encoding='utf8')
            for relative, content in model.get('assets', []):
                target = directory/relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            for entry in source.get('_asset_files', []):
                if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                    raise ValueError('Abaqus 外部资产记录无效')
                relative = str(entry[0]).replace('\\', '/').strip()
                relative_path = PurePosixPath(relative)
                if not relative or ':' in relative or relative_path.is_absolute() or any(part in {'', '.', '..'} for part in relative_path.parts):
                    raise ValueError('Abaqus 外部资产路径无效')
                source_path = Path(entry[1]).resolve()
                target = (directory/relative).resolve()
                if not target.is_relative_to(directory.resolve()):
                    raise ValueError('Abaqus 外部资产路径不能越过当前作业目录')
                if not source_path.is_file():
                    raise ValueError(f'Abaqus 外部资产不存在：{relative}')
                target.parent.mkdir(parents=True, exist_ok=True)
                import shutil
                shutil.copy2(source_path, target)
        else:
            model=prepare_model(source)
            (directory/'model.inp').write_text(abaqus_input(model),encoding='ascii')
        persisted = dict(model)
        # The input deck itself is already stored as model.inp.  Do not copy a
        # potentially very large raw deck into prepared.json or job metadata.
        persisted.pop('deck_text', None)
        if persisted.get('profile') == 'abaqus-deck/v1':
            persisted['parameters'] = {key: value for key, value in persisted.get('parameters', {}).items() if key not in {'deck', 'assets', '_asset_files'}}
            persisted.pop('assets', None)
        (directory/'prepared.json').write_text(json.dumps(persisted),encoding='utf8')
        # Local job policy; never modify the user's installation or license service.
        (directory/'abaqus_v6.env').write_text('lmlicensequeuing=OFF\nlmhanglimit=1\nlmsvrdownlimit=1\nask_delete=OFF\n',encoding='ascii')
        return model
    def preflight(self, installation, directory, run, progress):
        """Run Abaqus' own input processor/data check without solving.

        This is intentionally separate from ``execute``.  The preprocessor can
        ask the installed Abaqus version to validate a full open keyword deck
        before the user chooses to submit an analysis.
        """
        progress('正在用本机 Abaqus 检查输入文件')
        run(self._command(installation, directory, 'datacheck', 'cpus=1', 'interactive'),
            directory, 'datacheck.log', 180)
        dat = directory/'model.dat'
        if not dat.is_file():
            raise ValueError('Abaqus 输入检查未生成数据检查报告，请查看当前任务的诊断文件。')
        return dict(status='passed', message='本机 Abaqus 数据检查通过', report='model.dat', log='datacheck.log')
    def execute(self, installation, directory, run, progress):
        progress('正在检查输入与求解许可')
        run(self._command(installation, directory, 'cpus=1', 'interactive'),directory,'solver.log',180)
        status=(directory/'model.sta').read_text(errors='replace') if (directory/'model.sta').exists() else ''
        if not (directory/'model.odb').is_file() or 'COMPLETED SUCCESSFULLY' not in status.upper():
            raise ValueError('Abaqus 未成功完成分析，请检查许可、约束或网格；详细诊断保存在当前任务日志。')
        progress('正在读取位移和应力结果')
        try:
            run([installation.executable,'python',str(Path(__file__).with_name('export_odb.py')),str(directory)],directory,'export.log',90)
            return json.loads((directory/'preview/manifest.json').read_text(encoding='utf8'))
        except Exception as exc:
            # A native Abaqus solve can be valid even when the lightweight
            # viewer exporter does not understand a shell/beam/thermal/user
            # field.  Keep the authoritative ODB and expose the limitation as
            # data instead of converting a successful solve into a failed job.
            prepared = {}
            try:
                prepared = json.loads((directory/'prepared.json').read_text(encoding='utf8'))
            except (OSError, ValueError):
                pass
            if prepared.get('profile') != 'abaqus-deck/v1':
                raise
            preview = directory/'preview'
            preview.mkdir(parents=True, exist_ok=True)
            fallback = {
                'fields': [],
                'frames': [],
                'phases': [],
                'representation': 'abaqus-native-odb',
                'raw_results_only': True,
                'preview_error': str(exc),
                'notes': ['Abaqus 已完成分析；当前轻量预览器无法解释该 ODB 的字段。原始 model.odb、报告和日志仍可下载。'],
            }
            (preview/'manifest.json').write_text(json.dumps(fallback, ensure_ascii=False), encoding='utf8')
            return fallback

