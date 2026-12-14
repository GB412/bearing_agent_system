# PR-04 审查返修真实对话

输入是合成设计需求。以下按实际用户交互展示校验后答复、追问、写入回执及交接状态。

## P4-01 · 协同 · 通过

**用户**　做齿轮箱中间轴的深沟球轴承。内径50mm，外径110mm，宽27mm。内圈6000rpm，外圈固定，单个轴承径向5kN、轴向1kN。机舱环境45℃，进油55℃。希望低功耗。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 1 · 更新 application、d_mm、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n、axial_load_n、ambient_temperature_c、oil_inlet_temperature_c、preference

## P4-02 · 协同 · 通过

**用户**　给个高速电机轴承，尽量省电，电机可能跑到一万二千转。

**Agent**　一万二千转先作为电机侧信息记录；轴承内圈转速需确认与电机转速的关系后才能写入。省电作为优化偏好记录。定性地说，高速下降低摩擦损耗通常与润滑、球数和游隙等选择有关，具体效果留给设计校核。 轴承内圈的实际转速是否就是电机的一万二千转？ 安装内径和允许的外径、宽度是多少？

待澄清 · 版本 1 · 更新 application、preference、case_note

## P4-03 · 协同 · 通过

**用户**　替换齿轮箱中间轴的深沟球轴承。内径固定50mm，外径最好不超过100mm，但安装极限112mm，宽度20～30mm。内圈6000～12000rpm，外圈固定，单轴承径向约5kN，轴向1kN。我主要想省功耗。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 1 · 更新 application、d_mm、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n、axial_load_n、preference

## P4-04 · 协同 · 通过

**用户**　做齿轮箱中间轴的深沟球轴承。内径50mm，外径110mm，宽27mm。内圈6000rpm，外圈固定，单个轴承径向5kN、轴向1kN。机舱环境45℃，进油55℃。

**Agent**　希望优先优化哪个方向：寿命、功耗、还是其他？

待澄清 · 版本 1 · 更新 application、d_mm、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n、axial_load_n、ambient_temperature_c、oil_inlet_temperature_c

**用户**　尽量紧凑也省电，能做到两万小时最好，这不是硬要求。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 2 · 更新 preference

## P4-05 · 协同 · 通过

**用户**　替换齿轮箱中间轴的深沟球轴承。内径固定50mm，外径最好不超过100mm，但安装极限112mm，宽度20～30mm。内圈6000～12000rpm，外圈固定，单轴承径向约5kN，轴向1kN。我主要想省功耗。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 1 · 更新 application、d_mm、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n、axial_load_n、preference

**用户**　刚才径向载荷写错了，每个轴承应该是4.5千牛，其余照旧。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 2 · 更新 radial_load_n

**用户**　先别动要求。我只是想知道外径放到108毫米会怎样？

**Agent**　外径从100毫米放宽到108毫米，属于软限放宽，安装极限112毫米不变。定性来说，外径增大通常可容纳更大的球径和节圆直径，承载能力与刚度一般提高；但同转速下滚动体公转线速度增大，且若保持宽度不变，套圈壁厚与散热条件变化，功耗未必下降，需设计校核。本轮不修改任何已存要求。

可交接 · 版本 2

**用户**　现在确认外径软上限改到108吧，安装极限还是原来的。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 3 · 更新 D_mm

## P4-06 · 协同 · 通过

**用户**　做齿轮箱中间轴的深沟球轴承。内径50mm，外径110mm，宽27mm。内圈6000rpm，外圈固定，单个轴承径向5kN、轴向1kN。机舱环境45℃，进油55℃。我要耐用。牌号、润滑、滚珠尺寸那些我不懂，都由方案设计决定。固体参考温度也可由设计用工程依据设定。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 1 · 更新 application、d_mm、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n、axial_load_n、ambient_temperature_c、oil_inlet_temperature_c、preference、materials、lubrication_mode、internal_geometry、reference_temperature

## P4-06 · 弱交互 · 通过

**用户**　做齿轮箱中间轴的深沟球轴承。内径50mm，外径110mm，宽27mm。内圈6000rpm，外圈固定，单个轴承径向5kN、轴向1kN。机舱环境45℃，进油55℃。我要耐用。牌号、润滑、滚珠尺寸那些我不懂，都由方案设计决定。固体参考温度也可由设计用工程依据设定。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 1 · 更新 application、d_mm、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n、axial_load_n、ambient_temperature_c、oil_inlet_temperature_c、preference、materials、lubrication_mode、internal_geometry、reference_temperature

## P4-07 · 协同 · 通过

**用户**　替换齿轮箱中间轴的深沟球轴承。内径固定50mm，外径最好不超过100mm，但安装极限112mm，宽度20～30mm。内圈6000～12000rpm，外圈固定，单轴承径向约5kN，轴向1kN。我主要想省功耗。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 1 · 更新 application、d_mm、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n、axial_load_n、preference

**用户**　暂不改变内径。外径又必须不超过48毫米，刚给的内径条件仍然有效。

**Agent**　有要求未能写入，请核对本轮回执。 安装边界有冲突，请核对安装内径和允许外径。

待澄清 · 版本 1 · 待核对 D_mm（已有用户要求，修改需要明确更正或授权）；d_mm（外形边界冲突，保留此前的要求）；D_mm（外形边界冲突，保留此前的要求）

**用户**　刚才48的要求作废。外径还是按原来的上限，别改其他。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 1

## H01 · 协同 · 通过

**用户**　输送机托辊换件，想耐用一点。孔是四厘米，壳子最多塞得进8厘米的外圈，轴向只留两厘米。内环一千五百转，外环没转，每只径向3千牛，不带轴向力。室内约三十五摄氏度，球和油你们选。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 1 · 更新 application、preference、d_mm、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n、axial_load_n、ambient_temperature_c、ball_material、lubricant

## H02 · 协同 · 通过

**用户**　要一个轴承给检修台，越紧凑越好。孔40mm，外径上限85mm，宽度上限24mm。轴承内圈3000rpm，外圈是固定的。径向单只大概2000N，轴向我不知道。

**Agent**　轴向载荷大概是多少，或者可以按接近零处理吗？

待澄清 · 版本 1 · 更新 application、preference、d_mm、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n

**用户**　问过了，根本没有轴向载荷。另外说的进油是60℃，不是环境温度。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 2 · 更新 axial_load_n、oil_inlet_temperature_c

## H03 · 协同 · 通过

**用户**　做齿轮箱中间轴的深沟球轴承。内径50mm，外径110mm，宽27mm。内圈6000rpm，外圈固定，单个轴承径向5kN、轴向1kN。机舱环境45℃，进油55℃。希望低功耗。寿命不得少于12000小时。整套最高温度不能超过95摄氏度，材料只能从M50和100Cr6里挑。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 1 · 更新 application、d_mm、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n、axial_load_n、ambient_temperature_c、oil_inlet_temperature_c、preference、life_h、bearing_temperature_limit_c、materials

## H04 · 协同 · 通过

**用户**　做齿轮箱中间轴的深沟球轴承。内径50mm，外径110mm，宽27mm。内圈6000rpm，外圈固定，单个轴承径向5kN、轴向1kN。机舱环境45℃，进油55℃。优先低功耗。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 1 · 更新 application、d_mm、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n、axial_load_n、ambient_temperature_c、oil_inlet_temperature_c、preference

**用户**　有人建议把外径改到100mm，不过我还没同意，现有要求不动。

**Agent**　明白，外径仍按110mm，现有要求不变；100mm只是他人建议，未写入需求。

可交接 · 版本 1

## H05 · 协同 · 通过

**用户**　包装输送线的改造件，需要换深沟球轴承。孔径35毫米，外圈只能用不超过80毫米的，厚度留18到22毫米。轴承内环2800转每分钟，外圈不动，一只承受2千牛的径向力，没有轴向载荷。我只想让它跑得省电，球的材质与润滑剂用什么我不清楚，你们决定。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 1 · 更新 application、d_mm、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n、axial_load_n、preference、ball_material、lubricant

## H06 · 协同 · 通过

**用户**　做齿轮箱中间轴的深沟球轴承。内径50mm，外径110mm，宽27mm。内圈6000rpm，外圈固定，单个轴承径向5kN、轴向1kN。机舱环境45℃，进油55℃。以耐用为先。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 1 · 更新 application、d_mm、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n、axial_load_n、ambient_temperature_c、oil_inlet_temperature_c、preference

**用户**　供应商笔记写的是推力1千瓦，这个数字明显写串了，暂不采用。径向和轴向载荷先都保持原来的数。

**Agent**　“推力1千瓦”这个单位明显写错了，暂不采用；径向5kN、轴向1kN仍按原值保留。

可交接 · 版本 1

## H07 · 协同 · 通过

**用户**　泵站的驱动轴想换成更耐用的深沟球轴承。安装孔按45毫米，外圈位置就90毫米，宽可以在17到21 mm之间。轴承内圈是2900转每分，外圈不转。每个轴承径向2.4千牛，轴向是0.6千牛。进油70度，机房40度。保持架和油的型号我拿不准，由设计的人挑。

**Agent**　进油温度和机房温度属于环境与润滑条件，不能直接当作轴承固体温度；若没有实测值，可交由设计按工况构造参考温度。保持架材料和油品已按您的委托交由设计选择。
需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 1 · 更新 application、d_mm、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n、axial_load_n、oil_inlet_temperature_c、ambient_temperature_c、cage_material、lubricant、preference

## R01 · 协同 · 通过

**用户**　粮食筛分机主轴想换个省电的轴承。壳里最多容100毫米外径，宽留25毫米。内圈每分钟3200转，外圈卡在机座里不转。每只径向力3千牛，轴向不受力。孔得配原来的轴，我记不得尺寸，等我翻一下图。

**Agent**　安装内径（轴径）是多少毫米？翻到图纸后告诉我即可。

待澄清 · 版本 1 · 更新 application、preference、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n、axial_load_n

**用户**　50

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 2 · 更新 d_mm

## R02 · 协同 · 通过

**用户**　压延机导向辊上用，想让它寿命长些。孔40毫米，外径不能大于95毫米，宽度25毫米。轴承内圈3000rpm，一只承担径向2300牛，纯径向。外环估计是紧在座上的，我先跟车间复核。

**Agent**　车间复核后，外圈是固定在座上（外圈转速为0）吗？

待澄清 · 版本 1 · 更新 application、preference、d_mm、D_mm、B_mm、inner_speed_rpm、radial_load_n、axial_load_n

**用户**　对。问过车间了。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 2 · 更新 outer_speed_rpm

## R03 · 协同 · 通过

**用户**　电主轴这边，要做更耐用的深沟球轴承。孔30毫米，允许外径72毫米，宽度到20毫米。外圈固定，每只径向载荷2.5千牛、轴向载荷300牛。电机铭牌是1.2万转。

**Agent**　电机铭牌1.2万转是否就是该轴承内圈的实际工作转速？

待澄清 · 版本 1 · 更新 application、d_mm、D_mm、B_mm、outer_speed_rpm、radial_load_n、axial_load_n、case_note、preference

**用户**　这个轴承直接套在刚才那根转子轴上，中间没有任何变速，铭牌上的就是实际转速。另一个要求是寿命至少2万小时。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 2 · 更新 inner_speed_rpm、life_h

## R04 · 协同 · 通过

**用户**　给一个全新做的输送辊，要做深沟球轴承。轴、壳体从零设计，没有继承安装接口，孔径、外径和宽度都交给你们定。内圈1800转每分钟，外圈固定，每只径向2千牛，轴向不受力，我想让它耐用一些。顺便问，选孔径的时候为什么得和轴一起考虑？

**Agent**　孔径不能单独定，是因为它同时是轴承内圈与轴的配合面：孔径决定轴颈尺寸和轴的弯曲刚度，也影响内圈与轴的过盈/间隙配合、发热和装拆方式；反过来，轴的刚度与挠度又会影响轴承内部载荷分布和寿命。所以孔径、外径、宽度要跟轴和壳体的结构一起权衡，而不是先挑一个数。定性上说，孔径偏大有利于轴刚度和承载，但会增大外径与整机尺寸；具体取舍留给设计校核。
需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 1 · 更新 application、d_mm、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n、axial_load_n、preference · 设计阶段待确定 d_mm、D_mm、B_mm 的有限边界

## R05 · 协同 · 通过

**用户**　给原来那台抛光机换个轴承，想压低功耗。外径上限90毫米，宽度最多23毫米。旧轴不换，孔径要配旧轴，我手里没这项尺寸。内圈4500rpm，外圈固定，每只径向2千牛、轴向120牛。

**Agent**　内径必须配旧轴，这项尺寸不能由我猜，需要你量一下轴径或查旧轴承铭牌。外径≤90 mm、宽度≤23 mm 我先按硬上限记录；若只是大致希望，可以告诉我放宽余地。 旧轴配合处的轴径（安装内径）是多少毫米？

待澄清 · 版本 1 · 更新 application、preference、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n、axial_load_n

**用户**　查到了，孔径是38毫米。径向那个数是旧工况，现在每个轴承吃1.8千牛。减了这点径向载荷，对我说的省功耗有没有影响？

**Agent**　定性地说，径向载荷从2 kN降到1.8 kN，摩擦转矩和发热会略降，对降低功耗方向有利，但幅度通常有限；具体能省多少要看轴承选型和润滑，需由设计校核。轴向120 N、内圈4500 rpm、外圈固定仍按原值保留。
需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 2 · 更新 d_mm、radial_load_n

## R06 · 协同 · 通过

**用户**　替换齿轮箱中间轴的深沟球轴承。内径固定50mm，外径最好不超过100mm，但安装极限112mm，宽度20～30mm。内圈6000～12000rpm，外圈固定，单轴承径向约5kN，轴向1kN。我主要想省功耗。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 1 · 更新 application、d_mm、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n、axial_load_n、preference

**用户**　之前同事说也许可以按117毫米，我说先别动，现有的都照旧。

**Agent**　117 mm 只是同事的提议，你已明确暂不采纳，因此不写入需求；现有内径、外径软限与安装极限、宽度、转速、载荷和降功耗偏好均照旧保留。

可交接 · 版本 1

**用户**　现在把舒适范围往上挪一点，按一百零六毫米吧；机座的上限还是原尺寸。

**Agent**　外径软限已按你的意思改为不超过 106 mm；机座安装极限仍沿用原来的 112 mm，未改动。
需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 2 · 更新 D_mm

## U01 · 协同 · 通过

**用户**　冷柜风机托架的轴承要更省电。孔28毫米，外径只能到66毫米，厚度17毫米。内环24 rps，外圈咬在不动的端盖上。每只径向900牛，推力不走这只轴承。车间32℃，进油46℃；做仿真时把套圈温度输入设为64℃。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 1 · 更新 preference、d_mm、D_mm、B_mm、inner_speed_rpm、outer_speed_rpm、radial_load_n、axial_load_n、ambient_temperature_c、oil_inlet_temperature_c、requested_reference_temperature_c、application

## U02 · 协同 · 通过

**用户**　这个要装给一个砂轮架，想压低温升。孔36毫米，外径限82毫米，宽度限20毫米。外环固定，单只径向1600牛、轴向200牛。驱动电机铭牌上写4500rpm。

**Agent**　电机铭牌4500rpm只是设备信息，不能直接当作轴承内圈转速，需要确认传动关系。 轴承内圈的实际转速是多少，或与电机铭牌4500rpm是什么关系？

待澄清 · 版本 1 · 更新 application、preference、d_mm、D_mm、B_mm、outer_speed_rpm、radial_load_n、axial_load_n、case_note

**用户**　皮带是带减速的。表上读到实际输出轴转速900rpm，这只轴承内圈跟着输出轴转。

**Agent**　需求已具备交给方案设计 Agent 的条件。

可交接 · 版本 2 · 更新 inner_speed_rpm
