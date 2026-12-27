from tianix_solver_mcp.parameter_report import parameter_report


def test_pure_water_report_does_not_present_unused_solid_as_water_material():
    report = parameter_report(dict(particles=dict(enabled=False),
        water=dict(enabled=True,density=1000,bulk_modulus=2e6),
        material=dict(E=1e6,nu=.3)), [])
    assert '流体 / 体积模量（Pa） | 2000000.0' in report['table']
    assert '固体材料（固体关闭，不参与本次求解） / 弹性模量' in report['table']
