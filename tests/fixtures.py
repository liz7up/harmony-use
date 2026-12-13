PARAMS = """const.product.devicetype=2in1\x20
const.product.model=HAD-W32\x20
const.ohos.apiversion=26\x20
const.ohos.fullname=OpenHarmony-7.0.0.130\x20
"""

DMS = """---------------- Screen ID: 0 ----------------
Width:                        3120
Height:                       2080
Density:                      1.9
Rotation:                     0
activeModes<id, W, H, RS>:    0, 3120, 2080, 120
Bounds<L,T,W,H>:              0, 0, 3120, 2080,
---------------- Screen ID: 1 ----------------
Width:                        1920
Height:                       1080
Density:                      1.0
Rotation:                     0
"""

WMS = """WindowName           DisplayId Pid     WinId Type Mode Flag ZOrd Orientation [ x    y    w    h    ] [ OffsetX OffsetY ] [ ScaleX  ScaleY  PivotX  PivotY  ]
hishell0             0         18809   72    1    1    0    122  0           [ 0    0    3120 2080 ] [ 0       0       ] [ 1       1       0.5     0.5     ]
videoplayer0         0         30052   115   1    102  0    118  0           [ 646  218  1140 1152 ] [ 0       0       ] [ 1       1       0.5000960.499857]
-----
hiddenwin            0         30000   116   1    1    0    -1   0           [ 1    2    300 400 ] [ 0       0       ] [ 1       1       0.5     0.5     ]
Focus window: 72
All Focus window:
DisplayId: 0 WindowId: 72
SingleHand: X[0] Y[0] scale[1]
Total window num: 82
Highlighted windows: 72
"""

WMS_MULTI_FOCUS = WMS.replace(
    "DisplayId: 0 WindowId: 72\nSingleHand:",
    "DisplayId: 0 WindowId: 72\nDisplayId: 1 WindowId: 115\nSingleHand:",
)

MMI_C = """Display Info
| ID | X | Y | Width | Height | DPI | Name | Uniq |
| 0  | 0 | 0 | 3120  |  2080  | 304 | display0 | default0 |
Cursor Info
| hasDisplay | hasPointerDevice | lastPhysicalX | lastPhysicalY | pid | windowId |
| 1 | 1 | 1171 | 898 | 18809 | 72 | 76 | 76 | 128 | 128 |
"""

MMI_L = "  Display 0, lastInputTime:87602442343(us), [hour:24][minute:20][second:02][millisecond:442][microsecond:270]\n"

BM_A = """ID: 100:
\tcom.huawei.hmos.settings
\tcom.example.demo
"""

BM_N = """header line
{"hapModuleInfos":[{"mainElementName":"com.huawei.hmos.settings.MainAbility"}],"abilityInfos":[{"name":"FallbackAbility"}]}
"""

LAYOUT = {
    "attributes": {
        "type": "root",
        "bounds": "[0,0][3120,2080]",
        "visible": "true",
        "enabled": "true",
        "bundleName": "com.example.ui",
        "hostWindowId": "72",
    },
    "children": [
        {
            "attributes": {
                "type": "Column",
                "bounds": "[50,50][800,500]",
                "visible": "true",
                "enabled": "true",
            },
            "children": [
                {
                    "attributes": {
                        "type": "Column",
                        "bounds": "[50,50][800,500]",
                        "visible": "true",
                        "enabled": "true",
                    },
                    "children": [
                        {
                            "attributes": {
                                "type": "Button",
                                "text": "OK",
                                "bounds": "[100,100][300,180]",
                                "clickable": "true",
                                "enabled": "true",
                                "visible": "true",
                                "id": "ok_button",
                            },
                            "children": [],
                        }
                    ],
                }
            ],
        },
        {
            "attributes": {
                "type": "Text",
                "text": "Hidden",
                "bounds": "[0,0][0,0]",
                "visible": "true",
                "enabled": "true",
            },
            "children": [],
        },
        {
            "attributes": {
                "type": "Button",
                "text": "Disabled",
                "bounds": "[10,10][100,80]",
                "visible": "true",
                "enabled": "false",
            },
            "children": [],
        },
        {
            "attributes": {
                "type": "TextInput",
                "hint": "输入姓名",
                "bounds": "[350,100][700,180]",
                "visible": "true",
                "enabled": "true",
                "key": "name_input",
            },
            "children": [],
        },
        {
            "attributes": {
                "type": "Text",
                "text": "你好",
                "description": "问候",
                "bounds": "[400,200][700,260]",
                "visible": "true",
                "enabled": "true",
            },
            "children": [],
        },
    ],
}

JPEG = b"\xff\xd8" + b"x" * 96 + b"\xff\xd9"
