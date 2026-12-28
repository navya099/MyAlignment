# 평면선형

`AlignmentBuilder`는 PI 좌표, 곡선 반경, 진입·진출 완화곡선장으로 선형을 만듭니다. 각 제원 리스트를 PI 좌표 순서에 맞추고 첫 점과 끝 점의 반경은 `None`으로 둡니다. 가용 접선장을 넘어서는 반경이나 완화곡선은 오류로 처리합니다.

빌더의 설정 메서드는 같은 인스턴스를 수정하고 반환합니다. 설정이 독립적인 여러 선형을 만들 때는 선형마다 새 빌더를 생성하세요. 같은 빌더에서 PI 개수를 바꾸면 생략한 제원의 기본값은 새 개수에 맞춰 적용됩니다. 직접 지정한 반경과 완화곡선장 목록도 새 PI 개수에 맞게 갱신하세요.

## PI 좌표에서 바로 생성

`Alignment.from_pi_coords()`에 좌표 목록이나 제너레이터를 전달하면 선형을 바로 만들 수 있습니다. 반경을 생략하면 인접 PI를 직선으로 연결합니다. 기존 종단은 `profiles=`로 한꺼번에 연결할 수 있습니다.

```python
from myalignment.alignment import Alignment

axis = Alignment.from_pi_coords(
    [(0, 0), (150, 0), (150, 150)], name="Main",
    radii=[None, 40, None], entry_lengths=[0, 12, 0], start_station=1000,
)
assert axis.start_station == 1000
assert len(axis.entities) == 5
```

`entry_lengths`만 전달하면 진입과 진출에 같은 완화곡선장을 사용합니다. 비대칭 완화곡선에는 `exit_lengths`도 전달합니다.

## 좌표 조회와 편집

```python
import math

from myalignment.alignment.alignment_builder import AlignmentBuilder
from myalignment.enum.spiraltype import SpiralType
from myalignment.structure.factory import StructureFactory

bridge = StructureFactory.create_structure("교량", "Bridge A", 1030, 1050)
axis = (
    AlignmentBuilder("Main")
    .with_pi_coords([(0, 0), (150, 0), (150, 150)])
    .with_radii([None, 40, None])
    .with_spiral_lengths(entry=[0, 12, 0], exit=[0, 16, 0], spiral_type=SpiralType.Clothoid)
    .with_start_station(1000)
    .with_structure(bridge)
    .build()
)

point = axis.point_at(1040, offset=3)
projected = axis.project(point)
assert math.isclose(projected.station, 1040)
assert math.isclose(projected.offset, 3)
assert axis.structure_at(1040).name == "Bridge A"

with axis.modify() as edit:
    edit.rename("Main Revised").update_pi_and_radius(1, radius=42)
revised = edit.result
assert revised.name == "Main Revised"
assert axis.name == "Main"
```

`project()`는 거리와 접선 방향을 포함한 `ProjectionResult`를 반환합니다. 측점과 횡거만 필요하면 `station_offset_of()`를 사용합니다. 곡선의 실제 시작·종료 측점 또는 방위각은 `entities`, `entity_at_station()`, `tangent_at()`에서 조회합니다.

트랜잭션은 정상적으로 종료되면 `result`를 제공합니다. 선형 수정 시 연결 객체의 측점이 갱신됩니다. 같은 트랜잭션에서 새로 공급하는 종단과 구조물은 편집 후 측점 기준으로 입력합니다.

## 교차 및 측점 방정식

```python
from myalignment.alignment.alignment_builder import AlignmentBuilder

axis = (
    AlignmentBuilder("Main").with_pi_coords([(0, 0), (100, 0)])
    .with_start_station(1000).build()
    .add_station_equation(1050, 2000)
)
crossing = AlignmentBuilder("Crossing").with_pi_coords([(73, -10), (73, 10)]).build()
hit, = axis.intersection_with(crossing)
assert hit.station == 1073
assert axis.raw_to_display_station(hit.station) == 2023
assert axis.display_to_raw_stations(2023) == (1073.0,)
```

`intersection_with()`는 호출한 선형의 원시 측점으로 교차점을 반환합니다. 요소의 겹침 구간은 양 끝점을 반환합니다. 한 표시 측점에 여러 원시 측점이 대응할 수 있으므로 다중 후보에는 `display_to_raw_stations()`를 사용합니다. `display_to_raw_station()`은 일치하는 원시 측점이 하나일 때만 값을 반환합니다.

`source.intersections_with_elevations(target)`은 각 평면 교차점의 `point`(XY), `source_station`, `target_station`, `source_elevation`, `target_elevation`을 반환합니다. 측점은 두 선형 각각의 원시 측점입니다. 표고는 FG를 우선 사용하고 FG가 없으면 EG를 사용합니다. `source_profile=`과 `target_profile=`으로 종단을 직접 지정할 수 있고, 종단이 없거나 해당 측점이 종단 범위 밖이면 표고는 `None`입니다. 서로 다른 측점 쌍이 같은 XY에서 교차하면 각 쌍을 반환합니다.

`offset_alignment()`는 오른쪽 양수 규약으로 평행 선형을 만들고 새 길이에 따라 측점을 갱신합니다. `reversed_alignment()`는 진행 방향을 바꿉니다. 재생성이 필요한 저장 코리더 표면이나 크로스오버 기하는 새 모델에 맞춰 다시 계산합니다.

## 선형 제원표

`AlignmentTableRenderer`는 직선, 원곡선, 완화곡선의 제원을 각각 또는 하나의 통합 표로 그립니다. 측점은 원시 측점으로 표시합니다. 방위각은 +X축에서 반시계 방향으로 잰 도 단위 값이며, Delta는 요소 내부의 방향 변화량을 도 단위로 표시합니다.

```python
from cadgeom import Point2d

from myalignment.alignment import AlignmentBuilder, AlignmentTableStyle
from myalignment.export.dxf_writer import DxfWriter
from myalignment.render.alignment_renderer import AlignmentRenderer
from myalignment.render.alignment_table_renderer import AlignmentTableRenderer

axis = (
    AlignmentBuilder("Main")
    .with_pi_coords([(0, 0), (150, 0), (150, 180)])
    .with_radii([None, 40, None])
    .with_spiral_lengths([0, 12, 0], [0, 16, 0])
    .with_start_station(1000)
    .build()
)
style = AlignmentTableStyle.segment_style()
assert len(AlignmentTableRenderer.collect_rows(axis, style)) == 5
scene = AlignmentTableRenderer.render(
    AlignmentRenderer.render_plan(axis), axis, style, Point2d(0, -30),
)
DxfWriter(scene).write("alignment-table.dxf")
```

`line_style()`, `curve_style()`, `spiral_style()`로 요소 유형을 선택할 수 있습니다. `TableColumnSpec`으로 제목, 폭, 숫자 형식을 지정합니다. 폭을 0으로 두면 내용에 맞게 계산합니다. `sort_by`는 표에 표시하지 않는 열에도 적용할 수 있습니다. `split_table=True`를 쓰면 `max_rows_per_table`씩 나눠 제목과 머리글이 있는 표를 오른쪽에 배치합니다.

적용할 수 없는 제원은 빈 셀로 둡니다. 완화곡선의 반경에는 원곡선 쪽 끝의 반경을 표시하고, A 값은 클로소이드 모델의 설계 파라미터에서 계산합니다.

## 원곡선·완화곡선 레이블

기본 레이블 세트는 원곡선과 완화곡선의 중앙에 제원을 표시합니다. `CurveLabelStyle.detailed()`는 외선장, 중앙종거, 현장과 양 끝 측점을 추가합니다. `SpiralLabelStyle.stations()`는 인접 요소에 따라 TS·SC·CS·ST 측점을 표시합니다. 개별 BC·EC 좌표 레이블은 `AlignmentLabelStyle.curve_point_style()`로 추가합니다.

```python
from myalignment.alignment import AlignmentBuilder, CurveLabelStyle, SpiralLabelStyle
from myalignment.alignment.label_set import AlignmentLabelSet
from myalignment.alignment.label_style import AlignmentLabelStyle
from myalignment.alignment.label_type import AlignmentLabelType
from myalignment.export.dxf_writer import DxfWriter
from myalignment.render.alignment_renderer import AlignmentRenderer

axis = (
    AlignmentBuilder("Main").with_pi_coords([(0, 0), (150, 0), (150, 180)])
    .with_radii([None, 40, None]).with_spiral_lengths([0, 12, 0], [0, 16, 0]).build()
)
labels = (
    AlignmentLabelSet.standard()
    .with_style(AlignmentLabelType.CURVE, CurveLabelStyle.detailed())
    .with_style(AlignmentLabelType.SPIRAL, SpiralLabelStyle.stations())
    .with_style(AlignmentLabelType.CURVE_POINT, AlignmentLabelStyle.curve_point_style())
)
scene = AlignmentRenderer.render_plan(axis.with_label_set(labels), render_labels=True)
assert any(primitive.style.layer == "C-ALIGN-CURVE-LABEL" for primitive in scene.primitives)
DxfWriter(scene).write("curve-spiral-labels.dxf")
```

`angle_format`은 `dms` 또는 `decimal`을 사용합니다. 레이블의 측점에는 측점 방정식이 적용됩니다. `CurveSpiralExtractor`는 원시 측점과 라디안 각도, 완화곡선 시작 접선 좌표계의 끝점 `x`, `y`를 반환합니다. A 값은 클로소이드에 해당하며, 적용할 수 없는 제원이나 전이 측점은 대시로 표시됩니다.

`render_curves=False`와 `render_spirals=False`로 해당 유형의 중앙 제원 레이블을 숨길 수 있습니다. 겹침 방지는 `stagger_config=`로 설정합니다. 기존 장면에 한 유형만 추가하려면 `CurveLabelRenderer.render()` 또는 `SpiralLabelRenderer.render()`를 사용합니다.

## 측점·횡거 레이블

`StationOffsetLabel`은 고정 XY 또는 원시 측점과 횡거에 배치합니다. 고정점은 선형을 수정해도 XY를 유지하며 새 선형에 투영해 값을 다시 계산합니다. 상대점은 지정한 원시 측점과 횡거를 유지하며 선형과 함께 움직입니다. 횡거는 진행 방향 기준 왼쪽이 음수, 오른쪽이 양수입니다.

```python
from cadgeom import Point2d
from myalignment.alignment.alignment_builder import AlignmentBuilder
from myalignment.alignment.station_offset_label import StationOffsetLabel
from myalignment.alignment.station_offset_label_style import StationOffsetLabelStyle
from myalignment.export.dxf_writer import DxfWriter
from myalignment.render.alignment_renderer import AlignmentRenderer

axis = (
    AlignmentBuilder("Main").with_pi_coords([(0, 0), (100, 0)]).build()
    .add_station_equation(20, 200)
)
relative = StationOffsetLabel(relative_station=30, relative_offset=5)
fixed = StationOffsetLabel(
    label_style=StationOffsetLabelStyle.offset_only(),
    fixed_point=Point2d(45, 6),
)
axis = axis.with_station_offset_labels([relative, fixed])
assert relative.evaluate(axis)["Station Value"] == "210.00"
scene = AlignmentRenderer.render_plan(axis, render_labels=True)
DxfWriter(scene).write("station-offset-labels.dxf")
```

- 템플릿의 `<[Station Value]>`는 측점 방정식을 적용한 표시 측점이고 `<[Raw Station]>`은 원시 측점입니다. `Easting`과 `Northing`은 표식기 좌표입니다. 선형 위 투영점 좌표는 `Alignment Easting`과 `Alignment Northing`을 사용합니다.
- 다른 선형을 참조하려면 `reference_alignment_name`을 설정하고 `render_plan(reference_alignments=...)`에 이름별 선형을 전달합니다. `Ref Station`, `Ref Raw Station`, `Ref Offset`, `Ref Alignment Name` 필드를 사용할 수 있습니다. 측량점은 `reference_point_name`과 `reference_points`로 전달합니다. 템플릿에서 참조를 찾을 수 없으면 `???`로 표시합니다.
- 공통 스타일은 `AlignmentLabelSet.with_station_offset_style()`로 지정합니다. 개별 레이블의 `label_style`이 공통 스타일보다 우선합니다. `render_plan(station_offset_labels=...)`로 출력할 레이블을 임시 지정할 수 있습니다. 현재 선형 범위 밖의 상대 레이블은 일괄 출력에서 생략합니다.

## 평면도의 종단 기하점 레이블

`AlignmentLabelSet.with_profile_geometry()`는 표준 평면도 레이블에 PVI와 종단곡선 시작점(VPC)·끝점(VPT)을 추가합니다. `with_profile_geometry_style()`로 고점·저점, 구배 변경점, 종단 시작·끝까지 선택할 수 있습니다. 같은 측점의 기하점은 표식기를 공유하며 텍스트는 선형의 횡방향으로 쌓입니다.

```python
from myalignment.alignment.alignment_builder import AlignmentBuilder
from myalignment.alignment.label_set import AlignmentLabelSet
from myalignment.alignment.profile_geometry_label_style import ProfileGeometryLabelStyle
from myalignment.alignment.profile_geometry_label_type import ProfileGeometryPointLabelType
from myalignment.export.dxf_writer import DxfWriter
from myalignment.profile.profile import ProfileBuilder
from myalignment.render.alignment_renderer import AlignmentRenderer

profile = (
    ProfileBuilder("Design")
    .add_tangent(100, 140, 10, 12)
    .add_tangent(140, 200, 12, 10)
    .build()
)
labels = AlignmentLabelSet().with_profile_geometry_style(
    ProfileGeometryLabelStyle.with_grade_info(),
    labeled_points=(ProfileGeometryPointLabelType.GRADE_BREAK,),
)
axis = (
    AlignmentBuilder("Main").with_pi_coords([(0, 0), (100, 0)])
    .with_start_station(100).build().add_station_equation(130, 300)
    .with_label_set(labels)
)
scene = AlignmentRenderer.render_plan(axis, render_labels=True, fg_profile=profile)
assert any("STA 310.00" in (primitive.text or "") for primitive in scene.primitives)
DxfWriter(scene).write("profile-geometry-labels.dxf")
```

`fg_profile=`로 레이블을 추출할 종단을 지정합니다. 생략하면 선형에 연결된 계획 종단을 사용합니다. 원시 측점으로 좌표를 계산하고 `<[Station Value]>`에는 측점 방정식을 적용합니다. 포물선 PVI의 표고는 접선 교점에서 가져오며, 고점·저점의 표고는 곡선에서 계산합니다. `show_leader=True`는 표식기에서 텍스트로 지시선을 추가합니다.

## LandXML 선형·종단 교환

`Alignment.from_landxml()`은 LandXML 1.2 문서에서 하나의 선형과 그에 연결된 종단을 읽습니다. 선형이 여러 개면 `alignment_name`으로 선택합니다. 평면 좌표의 북좌표·동좌표를 내부 XY에 맞추고, 미터·국제 피트·미국 측량 피트의 좌표, 측점, 종단 표고와 곡선 길이를 미터로 변환합니다.

```python
from math import isclose

from myalignment.alignment import Alignment
from myalignment.profile import Profile

axis = Alignment.from_pi_coords(
    [(0, 0), (120, 0)], name="본선", start_station=1000,
    profiles=[Profile.from_pvis([(1000, 95), (1060, 98, 30), (1120, 96)], name="계획고")],
)
axis.to_landxml("alignment.xml")
restored = Alignment.from_landxml("alignment.xml", alignment_name="본선")
assert isclose(restored.start_station, 1000)
assert isclose(restored.fg_profile.elevation_at(1060), axis.fg_profile.elevation_at(1060))
```

직선, 원곡선, 한쪽 끝이 직선에 접하는 클로소이드와 일본식 3차 완화곡선을 읽습니다. 180°를 넘는 원곡선은 연속된 원곡선 요소로 나눕니다. 일본식 3차 완화곡선은 파일의 접선 기준 좌표와 지정 길이를 사용합니다. Civil 3D의 `OffsetData`에 원본 길이·반경과 횡거가 있으면 전체 구간의 오프셋 완화곡선을 복원합니다. 부분 구간의 `OffsetData`는 지원 범위 밖입니다. 종단은 `ProfSurf/PntList2D` 현황 종단과 `ProfAlign`의 PVI·대칭 포물선·비대칭 포물선을 처리합니다. 파일의 원시 측점과 측점 방정식으로 표시 측점을 다시 계산합니다.

`to_landxml()`은 선형 하나와 산출된 종단 기하를 미터 단위 새 파일에 기록합니다. 좌표계 정보, 동적 EG의 원본 TIN 연결, 도면 스타일은 별도로 관리합니다. 원형 종곡선과 LandXML 일본식 3차 곡선과 기하가 다른 기존 방식의 일본식 3차 곡선은 변환 오류로 표시합니다.

오프셋 완화곡선은 `axis.offset_alignment(1.0).to_landxml("offset.xml", spiral_tolerance=0.001)`처럼 미터 단위 허용오차를 지정해 내보냅니다. 해당 완화곡선을 짧은 직선으로 분할하고 각 구간의 ¼·½·¾ 지점에서 편차를 검사합니다. 내보낸 직선 길이에 맞춰 원시 측점과 측점 방정식을 다시 계산합니다. 연결된 종단은 같은 수치의 표고 허용오차로 접선에 근사합니다. Civil 3D 형식으로 저장하려면 `axis.offset_alignment(2.2).to_landxml("offset.xml", civil3d_offset=True)`를 사용합니다. 평행 완화곡선을 `Spiral`과 `OffsetData`로 기록하며, 평면 선형의 요소와 원시 측점은 유지됩니다. 오프셋 측점에 따라 표고가 재매핑된 종단은 1 mm 표고 편차 기준으로 접선에 근사합니다. 두 내보내기 옵션 중 하나를 지정해야 합니다.

## 선형 관계 리포트

`alignment_relationship_report()`는 원본의 시작 측점부터 지정 간격으로 측점을 만들고 끝 측점도 포함합니다. 각 측점에서 원본 접선에 수직인 횡단선을 기준으로 대상 선형마다 가장 가까운 교차점을 선택합니다. 리포트에는 원본·대상 이름, 양쪽 원시 측점과 종단 표고, 원본 진행 방향 기준 우측 양수의 간격띄우기를 기록합니다. 교차점이나 해당 위치의 종단 표고가 없으면 CSV에 빈 칸을 기록합니다.

```python
from myalignment.alignment import Alignment, alignment_relationship_report, write_alignment_relationship_csv
from myalignment.profile import Profile

mainline = Alignment.from_pi_coords(
    [(0, 0), (500, 0)], name="본선", start_station=10400.0,
    profiles=(Profile.from_pvis([(10400, 100), (10650, 104, 80), (10900, 102)], name="계획고"),),
)
siding = Alignment.from_pi_coords([(150, -5), (450, -5)], name="부본선")
loop_track = Alignment.from_pi_coords([(100, 5), (500, 5)], name="유치선")

rows = alignment_relationship_report(
    mainline, [siding, loop_track], interval=20.0,
    start_station=10500.0, end_station=10900.0,
)
write_alignment_relationship_csv("선형관계.csv", rows)
```

표고는 각 선형의 FG를 우선 사용하고, FG가 없으면 EG를 사용합니다. 특정 종단을 사용하려면 `source_profile`이나 대상 선형 이름으로 조회하는 `target_profiles`를 전달합니다.

## 선형 증분측점보고서

`alignment_station_report()`는 지정 간격의 원시 측점과 종료 측점을 조회합니다. CSV 열은 `station`, `x`, `y`, `z`, `tangent_angle_deg`, `elevation`입니다. 접선각은 월드 +X축에서 반시계 방향으로 잰 도 단위 값입니다. `z`와 `elevation`은 같은 종단 표고를 기록하며, 해당 측점에 종단 표고가 없으면 두 열이 비어 있습니다.

```python
from myalignment.alignment import Alignment, alignment_station_report, write_alignment_station_csv
from myalignment.profile import Profile

mainline = Alignment.from_pi_coords(
    [(0, 0), (500, 0)], name="본선", start_station=10400.0,
    profiles=(Profile.from_pvis([(10400, 100), (10650, 104, 80), (10900, 102)], name="계획고"),),
)

rows = alignment_station_report(mainline, interval=20.0, start_station=10500.0, end_station=10900.0)
write_alignment_station_csv("증분측점.csv", rows)
```

`profile`을 생략하면 계획 종단(FG), 현황 종단(EG) 순으로 선택합니다. 특정 종단을 사용하려면 `profile`로 지정합니다.

`include_horizontal_curve_points=True`를 지정하면 완화곡선과 원곡선의 시작·끝 측점이 추가됩니다. `include_vertical_geometry_points=True`를 지정하면 선택한 종단의 종곡선 시작(VPC/BVC), 종단 교점(PVI), 종곡선 끝(VPT/EVC)이 추가됩니다. 지정한 출력 범위 안에서 중복 측점은 한 행으로 합칩니다. PVI 행의 표고는 해당 측점에서 계산한 종단 표고입니다.

`align_to_interval=True`를 지정하면 원시 측점 0을 기준으로 간격의 정수배를 포함합니다. 예를 들어 시작 234, 끝 300, 간격 20이면 `234, 240, 260, 280, 300`을 출력합니다. 기본값은 시작 측점 기준입니다.
