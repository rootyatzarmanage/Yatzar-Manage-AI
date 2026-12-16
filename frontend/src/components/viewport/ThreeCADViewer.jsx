import React, { useRef, useState, useEffect, useCallback } from 'react';
import * as THREE from 'three';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { RotateCw, Flashlight, Sun, Moon, Maximize2, Minimize2, Pause, Play } from 'lucide-react';
import { resolveAssetUrl } from '../../utils/urlUtils';
import { disposeObject3DTree } from '../../utils/threeDispose';

export default function ThreeCADViewer({
  modelUrl = null,
  productName = '3D Product Model',
  meshStats = null,
  onLoaded = null,
  className = '',
}) {
  const mountRef = useRef(null);
  const rendererRef = useRef(null);
  const sceneRef = useRef(null);
  const cameraRef = useRef(null);
  const controlsRef = useRef(null);
  const currentModelRef = useRef(null);
  const throwLightRef = useRef(null);
  const throwFillRef = useRef(null);
  const gridHelperRef = useRef(null);
  const cameraDistanceRef = useRef(3.2);
  const targetCenterYRef = useRef(0.8);
  const loadSeqRef = useRef(0);
  const onLoadedRef = useRef(onLoaded);
  const autoRotateRef = useRef(false);
  const wireframeRef = useRef(false);
  const needsRenderRef = useRef(true);
  const isVisibleRef = useRef(true);
  const isSuspendedRef = useRef(false);
  const scheduleFrameRef = useRef(null);

  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState(null);
  const [autoRotate, setAutoRotate] = useState(false);
  const [wireframe, setWireframe] = useState(false);
  const [whiteBg, setWhiteBg] = useState(false);
  const [throwLight, setThrowLight] = useState(false);
  const [throwIntensity] = useState(1.8);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [renderingPaused, setRenderingPaused] = useState(false);

  useEffect(() => {
    onLoadedRef.current = onLoaded;
  }, [onLoaded]);

  useEffect(() => {
    wireframeRef.current = wireframe;
  }, [wireframe]);

  const requestRender = useCallback(() => {
    needsRenderRef.current = true;
    if (typeof scheduleFrameRef.current === 'function') {
      scheduleFrameRef.current();
    }
  }, []);

  // Initialize Scene, Renderer, Observers, and Demand-Driven Render Loop
  useEffect(() => {
    const currentMount = mountRef.current;
    if (!currentMount) return undefined;

    const width = Math.max(currentMount.clientWidth || 400, 1);
    const height = Math.max(currentMount.clientHeight || 450, 1);

    const scene = new THREE.Scene();
    scene.background = new THREE.Color('#080B11');
    sceneRef.current = scene;

    const camera = new THREE.PerspectiveCamera(45, width / height, 0.01, 1000);
    camera.position.set(2.5, 1.8, 2.5);
    cameraRef.current = camera;

    let renderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'default' });
    } catch {
      try {
        renderer = new THREE.WebGLRenderer({ antialias: false, alpha: true });
      } catch (fatalErr) {
        console.error('ThreeCADViewer: Fatal WebGL context creation error:', fatalErr);
        setLoadError('WebGL context creation failed. Browser GPU contexts may be exhausted.');
        return undefined;
      }
    }

    renderer.setSize(width, height);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
    renderer.shadowMap.enabled = false;
    renderer.shadowMap.type = THREE.PCFShadowMap;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.1;
    currentMount.appendChild(renderer.domElement);
    rendererRef.current = renderer;

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.05;
    controls.autoRotate = autoRotateRef.current;
    controls.autoRotateSpeed = 1.5;
    controlsRef.current = controls;

    // Lighting
    const ambientLight = new THREE.AmbientLight(0xffffff, 1.2);
    scene.add(ambientLight);

    const keyLight = new THREE.DirectionalLight(0xffffff, 2.0);
    keyLight.position.set(5, 8, 5);
    keyLight.castShadow = true;
    scene.add(keyLight);

    const fillLight = new THREE.DirectionalLight(0x60a5fa, 1.0);
    fillLight.position.set(-5, 2, -4);
    scene.add(fillLight);

    const rimLight = new THREE.DirectionalLight(0xa78bfa, 0.8);
    rimLight.position.set(0, -5, 3);
    scene.add(rimLight);

    const throwKey = new THREE.DirectionalLight(0xffffff, 0);
    throwKey.position.set(1.2, 1.8, 1.8);
    throwKey.visible = false;
    camera.add(throwKey);
    scene.add(camera);
    throwLightRef.current = throwKey;

    const throwFill = new THREE.HemisphereLight(0xffffff, 0x1e293b, 0);
    throwFill.visible = false;
    scene.add(throwFill);
    throwFillRef.current = throwFill;

    const gridHelper = new THREE.GridHelper(8, 16, 0x3b82f6, 0x1e293b);
    gridHelper.position.y = -0.002;
    scene.add(gridHelper);
    gridHelperRef.current = gridHelper;

    let animationId = null;
    let isDisposed = false;
    let dampingFramesLeft = 0;

    const tick = () => {
      animationId = null;
      if (isDisposed || document.hidden || !isVisibleRef.current || isSuspendedRef.current) {
        return;
      }

      const activeControls = controlsRef.current;
      let shouldContinue = false;

      if (activeControls) {
        activeControls.autoRotate = autoRotateRef.current;
        const moved = activeControls.update();
        if (autoRotateRef.current) {
          shouldContinue = true;
        } else if (moved) {
          dampingFramesLeft = Math.max(dampingFramesLeft, 12);
          shouldContinue = true;
        } else if (dampingFramesLeft > 0) {
          dampingFramesLeft -= 1;
          shouldContinue = true;
        }
      }

      if (needsRenderRef.current || shouldContinue) {
        needsRenderRef.current = false;
        renderer.render(scene, camera);
      }

      if (shouldContinue && !isDisposed) {
        animationId = requestAnimationFrame(tick);
      }
    };

    const scheduleFrame = () => {
      if (isDisposed || document.hidden || !isVisibleRef.current || isSuspendedRef.current) return;
      if (animationId === null) {
        animationId = requestAnimationFrame(tick);
      }
    };
    scheduleFrameRef.current = scheduleFrame;

    const handleControlsChange = () => {
      dampingFramesLeft = 18;
      needsRenderRef.current = true;
      scheduleFrame();
    };
    controls.addEventListener('change', handleControlsChange);
    scheduleFrame();

    const handleResize = () => {
      if (!currentMount || !rendererRef.current || !cameraRef.current) return;
      const w = Math.max(currentMount.clientWidth || 400, 1);
      const h = Math.max(currentMount.clientHeight || 450, 1);
      cameraRef.current.aspect = w / h;
      cameraRef.current.updateProjectionMatrix();
      rendererRef.current.setSize(w, h);
      needsRenderRef.current = true;
      scheduleFrame();
    };
    window.addEventListener('resize', handleResize);

    let resizeObserver = null;
    if (typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(handleResize);
      resizeObserver.observe(currentMount);
    }

    let intersectionObserver = null;
    if (typeof IntersectionObserver !== 'undefined') {
      intersectionObserver = new IntersectionObserver(
        (entries) => {
          const entry = entries[0];
          isVisibleRef.current = entry ? entry.isIntersecting : true;
          if (isVisibleRef.current) {
            needsRenderRef.current = true;
            scheduleFrame();
          } else if (animationId !== null) {
            cancelAnimationFrame(animationId);
            animationId = null;
          }
        },
        { threshold: 0.05 }
      );
      intersectionObserver.observe(currentMount);
    }

    const handleVisibilityChange = () => {
      if (document.hidden) {
        if (animationId !== null) {
          cancelAnimationFrame(animationId);
          animationId = null;
        }
      } else {
        needsRenderRef.current = true;
        scheduleFrame();
      }
    };
    document.addEventListener('visibilitychange', handleVisibilityChange);

    return () => {
      isDisposed = true;
      scheduleFrameRef.current = null;
      if (animationId !== null) {
        cancelAnimationFrame(animationId);
        animationId = null;
      }
      window.removeEventListener('resize', handleResize);
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      if (resizeObserver) resizeObserver.disconnect();
      if (intersectionObserver) intersectionObserver.disconnect();

      if (controlsRef.current) {
        try {
          controlsRef.current.removeEventListener('change', handleControlsChange);
          controlsRef.current.dispose();
        } catch { /* ignore */ }
        controlsRef.current = null;
      }

      if (sceneRef.current) {
        disposeObject3DTree(sceneRef.current);
        sceneRef.current.clear();
      }

      if (renderer) {
        try {
          renderer.renderLists?.dispose?.();
          renderer.dispose();
          if (typeof renderer.forceContextLoss === 'function') {
            renderer.forceContextLoss();
          }
          const gl = renderer.getContext ? renderer.getContext() : null;
          if (gl && typeof gl.getExtension === 'function') {
            const loseExt = gl.getExtension('WEBGL_lose_context');
            if (loseExt) loseExt.loseContext();
          }
        } catch (e) {
          console.warn('ThreeCADViewer: Error during renderer context loss:', e);
        }
        if (renderer.domElement && renderer.domElement.parentNode) {
          renderer.domElement.parentNode.removeChild(renderer.domElement);
        }
      }

      currentModelRef.current = null;
      throwLightRef.current = null;
      throwFillRef.current = null;
      gridHelperRef.current = null;
      rendererRef.current = null;
      sceneRef.current = null;
      cameraRef.current = null;
    };
  }, []);

  useEffect(() => {
    autoRotateRef.current = autoRotate;
    if (controlsRef.current) {
      controlsRef.current.autoRotate = autoRotate;
    }
    requestRender();
  }, [autoRotate, requestRender]);

  useEffect(() => {
    isSuspendedRef.current = renderingPaused;
    if (!renderingPaused) {
      requestRender();
    }
  }, [renderingPaused, requestRender]);

  // White / Dark Studio Viewport Canvas
  useEffect(() => {
    if (!sceneRef.current) return;
    if (gridHelperRef.current) {
      sceneRef.current.remove(gridHelperRef.current);
      disposeObject3DTree(gridHelperRef.current);
    }
    if (whiteBg) {
      sceneRef.current.background = new THREE.Color('#FFFFFF');
      const lightGrid = new THREE.GridHelper(8, 16, 0x94a3b8, 0xe2e8f0);
      lightGrid.position.y = -0.002;
      sceneRef.current.add(lightGrid);
      gridHelperRef.current = lightGrid;
    } else {
      sceneRef.current.background = new THREE.Color('#080B11');
      const darkGrid = new THREE.GridHelper(8, 16, 0x3b82f6, 0x1e293b);
      darkGrid.position.y = -0.002;
      sceneRef.current.add(darkGrid);
      gridHelperRef.current = darkGrid;
    }
    requestRender();
  }, [whiteBg, requestRender]);

  // Throw Light Inspection Rig
  useEffect(() => {
    if (throwLightRef.current) {
      throwLightRef.current.visible = throwLight;
      throwLightRef.current.intensity = throwLight ? throwIntensity * 1.8 : 0;
    }
    if (throwFillRef.current) {
      throwFillRef.current.visible = throwLight;
      throwFillRef.current.intensity = throwLight ? throwIntensity * 0.7 : 0;
    }
    requestRender();
  }, [throwLight, throwIntensity, requestRender]);

  // Load real GLB model with stale-response cancellation & texture cleanup
  useEffect(() => {
    if (!sceneRef.current) return undefined;

    const myLoadSeq = ++loadSeqRef.current;

    if (currentModelRef.current) {
      sceneRef.current.remove(currentModelRef.current);
      disposeObject3DTree(currentModelRef.current);
      currentModelRef.current = null;
      requestRender();
    }

    if (!modelUrl) {
      return undefined;
    }

    setLoading(true);
    setLoadError(null);

    const fullUrl = resolveAssetUrl(modelUrl);
    if (!fullUrl) {
      setLoading(false);
      setLoadError('Invalid 3D model URL.');
      return undefined;
    }

    const loader = new GLTFLoader();

    loader.load(
      fullUrl,
      (gltf) => {
        const model = gltf.scene;
        // Guard against stale async completion after unmount or model switch
        if (loadSeqRef.current !== myLoadSeq || !sceneRef.current) {
          disposeObject3DTree(model);
          return;
        }

        model.traverse((child) => {
          if (child.isMesh) {
            child.castShadow = true;
            child.receiveShadow = true;
            if (child.material) {
              const mats = Array.isArray(child.material) ? child.material : [child.material];
              for (const m of mats) {
                if (m) m.wireframe = wireframeRef.current;
              }
            }
          }
        });

        const box = new THREE.Box3().setFromObject(model);
        const size = box.getSize(new THREE.Vector3());
        const maxDim = Math.max(size.x, size.y, size.z) || 1.0;
        const targetScale = 1.55 / maxDim;
        model.scale.set(targetScale, targetScale, targetScale);

        box.setFromObject(model);
        const scaledSize = box.getSize(new THREE.Vector3());
        const scaledCenter = box.getCenter(new THREE.Vector3());

        model.position.x = -scaledCenter.x;
        model.position.z = -scaledCenter.z;
        model.position.y = -box.min.y;

        const targetY = scaledSize.y * 0.5;
        targetCenterYRef.current = targetY;

        if (gridHelperRef.current) {
          gridHelperRef.current.position.y = -0.002;
        }

        sceneRef.current.add(model);
        currentModelRef.current = model;

        const currentMount = mountRef.current;
        const w = Math.max(currentMount?.clientWidth || 400, 1);
        const h = Math.max(currentMount?.clientHeight || 350, 1);
        const radius = Math.sqrt(scaledSize.x * scaledSize.x + scaledSize.y * scaledSize.y + scaledSize.z * scaledSize.z) * 0.5;
        const fovRad = ((cameraRef.current?.fov || 45) * Math.PI) / 180;
        const aspect = w / h;
        let dist = radius / Math.sin(fovRad / 2);
        if (aspect < 1.0) {
          dist = dist / aspect;
        }
        dist *= 1.35;
        cameraDistanceRef.current = dist;

        if (controlsRef.current && cameraRef.current) {
          cameraRef.current.position.set(dist * 0.65, targetY + dist * 0.35, dist * 0.65);
          cameraRef.current.near = 0.05;
          cameraRef.current.far = 1000;
          cameraRef.current.updateProjectionMatrix();

          controlsRef.current.target.set(0, targetY, 0);
          controlsRef.current.update();
        }

        setLoading(false);
        requestRender();
        if (onLoadedRef.current) {
          onLoadedRef.current({ success: true, url: fullUrl });
        }
      },
      undefined,
      (err) => {
        if (loadSeqRef.current !== myLoadSeq) return;
        console.error('Error loading 3D GLB model:', err);
        setLoading(false);
        setLoadError('Failed to load generated 3D asset (.glb).');
        if (onLoadedRef.current) {
          onLoadedRef.current({ success: false, error: err?.message || 'GLB load failure' });
        }
      }
    );

    return () => {
      loadSeqRef.current += 1;
    };
  }, [modelUrl, requestRender]);

  // Toggle wireframe on active model
  useEffect(() => {
    if (currentModelRef.current) {
      currentModelRef.current.traverse((child) => {
        if (child.isMesh && child.material) {
          const mats = Array.isArray(child.material) ? child.material : [child.material];
          for (const m of mats) {
            if (m) m.wireframe = wireframe;
          }
        }
      });
      requestRender();
    }
  }, [wireframe, requestRender]);

  const setViewAngle = (angle) => {
    if (!controlsRef.current || !cameraRef.current) return;
    const dist = cameraDistanceRef.current || 3.0;
    const targetY = targetCenterYRef.current || 0.8;
    if (angle === 'front') {
      cameraRef.current.position.set(0, targetY, dist);
    } else if (angle === 'profile') {
      cameraRef.current.position.set(dist, targetY, 0);
    } else if (angle === 'rear') {
      cameraRef.current.position.set(0, targetY, -dist);
    } else if (angle === 'iso') {
      cameraRef.current.position.set(dist * 0.65, targetY + dist * 0.35, dist * 0.65);
    } else if (angle === 'top') {
      cameraRef.current.position.set(0, targetY + dist * 1.15, 0.001);
    }
    controlsRef.current.target.set(0, targetY, 0);
    controlsRef.current.update();
    requestRender();
  };

  useEffect(() => {
    const timer = setTimeout(() => {
      if (mountRef.current && rendererRef.current && cameraRef.current) {
        const w = Math.max(mountRef.current.clientWidth || 400, 1);
        const h = Math.max(mountRef.current.clientHeight || 450, 1);
        cameraRef.current.aspect = w / h;
        cameraRef.current.updateProjectionMatrix();
        rendererRef.current.setSize(w, h);
        requestRender();
      }
    }, 60);
    return () => clearTimeout(timer);
  }, [isFullscreen, requestRender]);

  return (
    <div className={`relative w-full rounded-2xl overflow-hidden bg-slate-950 border border-slate-800 shadow-xl transition-all ${
      isFullscreen
        ? 'fixed inset-0 z-50 h-screen w-screen rounded-none p-2 md:p-4 bg-black/95'
        : className || 'h-full min-h-[360px]'
    }`}>
      <div ref={mountRef} className="w-full h-full cursor-grab active:cursor-grabbing" />

      {loading && (
        <div className="absolute inset-0 bg-slate-950/75 backdrop-blur-xs flex flex-col items-center justify-center text-white z-20">
          <div className="w-9 h-9 border-2 border-brand-500 border-t-transparent rounded-full animate-spin mb-3"></div>
          <span className="text-xs font-semibold tracking-wide">Loading 3D CAD Asset (.glb)...</span>
        </div>
      )}

      {loadError && (
        <div className="absolute inset-0 bg-slate-950/85 backdrop-blur-xs flex flex-col items-center justify-center text-rose-400 z-20 p-6 text-center">
          <span className="text-xs font-bold mb-1">Asset Load Error</span>
          <span className="text-[11px] text-slate-300">{loadError}</span>
        </div>
      )}

      {/* Camera View Angle Presets */}
      <div className="absolute top-2.5 left-2.5 z-10 flex items-center gap-1 bg-slate-900/90 backdrop-blur-md px-2 py-1 rounded-xl border border-white/10 text-xs text-slate-300 shadow-md">
        <span className="font-semibold text-slate-400 text-[10px] uppercase tracking-wider mr-1">View:</span>
        <button type="button" onClick={() => setViewAngle('front')} className="hover:text-white px-1.5 py-0.5 rounded text-[11px] bg-slate-800/80 hover:bg-slate-700 transition-colors cursor-pointer">Front</button>
        <button type="button" onClick={() => setViewAngle('profile')} className="hover:text-white px-1.5 py-0.5 rounded text-[11px] bg-slate-800/80 hover:bg-slate-700 transition-colors cursor-pointer">Side</button>
        <button type="button" onClick={() => setViewAngle('rear')} className="hover:text-white px-1.5 py-0.5 rounded text-[11px] bg-slate-800/80 hover:bg-slate-700 transition-colors cursor-pointer">Rear</button>
        <button type="button" onClick={() => setViewAngle('iso')} className="hover:text-white px-1.5 py-0.5 rounded text-[11px] bg-brand-600 text-white font-semibold shadow-xs cursor-pointer">Iso</button>
        <button type="button" onClick={() => setViewAngle('top')} className="hover:text-white px-1.5 py-0.5 rounded text-[11px] bg-slate-800/80 hover:bg-slate-700 transition-colors cursor-pointer">Top</button>
      </div>

      {/* Interactive Controls Overlay */}
      <div className="absolute top-2.5 right-2.5 z-10 flex items-center gap-1.5">
        <button
          type="button"
          onClick={() => setRenderingPaused(!renderingPaused)}
          className={`p-1.5 rounded-xl text-xs font-semibold border backdrop-blur-md shadow-md cursor-pointer transition-colors ${
            renderingPaused
              ? 'bg-amber-500/25 text-amber-300 border-amber-500/50'
              : 'bg-slate-900/90 text-slate-300 border-white/10 hover:text-white hover:bg-slate-800'
          }`}
          aria-label={renderingPaused ? 'Resume viewport rendering' : 'Pause viewport rendering to save GPU'}
          title={renderingPaused ? 'Resume WebGL Rendering' : 'Pause WebGL Render Loop (GPU Saver)'}
        >
          {renderingPaused ? <Play className="w-3.5 h-3.5" /> : <Pause className="w-3.5 h-3.5" />}
        </button>

        <button
          type="button"
          onClick={() => setWhiteBg(!whiteBg)}
          className={`p-1.5 rounded-xl text-xs font-semibold border backdrop-blur-md shadow-md cursor-pointer transition-colors ${
            whiteBg
              ? 'bg-white text-slate-900 border-slate-300 shadow-sm ring-1 ring-slate-300'
              : 'bg-slate-900/90 text-slate-300 border-white/10 hover:text-white hover:bg-slate-800'
          }`}
          aria-label={whiteBg ? 'Switch to Dark Studio Canvas' : 'Switch to White Studio Canvas'}
          title={whiteBg ? 'Switch to Dark Studio Canvas' : 'Switch to White Studio Canvas'}
        >
          {whiteBg ? <Moon className="w-3.5 h-3.5 text-indigo-600" /> : <Sun className="w-3.5 h-3.5 text-amber-400" />}
        </button>

        <button
          type="button"
          onClick={() => setThrowLight(!throwLight)}
          className={`p-1.5 rounded-xl text-xs font-semibold border backdrop-blur-md shadow-md cursor-pointer transition-colors ${
            throwLight
              ? 'bg-amber-500/25 text-amber-300 border-amber-500/50 shadow-sm'
              : 'bg-slate-900/90 text-slate-300 border-white/10 hover:text-white hover:bg-slate-800'
          }`}
          aria-label={throwLight ? 'Turn Studio Lighting Off' : 'Turn Studio Spotlight On'}
          title={throwLight ? 'Turn Lighting Off' : 'Turn Studio Inspection Spotlight On'}
        >
          <Flashlight className={`w-3.5 h-3.5 ${throwLight ? 'text-amber-400 fill-amber-400/30' : ''}`} />
        </button>

        <button
          type="button"
          onClick={() => setAutoRotate(!autoRotate)}
          className={`p-1.5 rounded-xl text-xs font-semibold border backdrop-blur-md shadow-md cursor-pointer transition-colors ${
            autoRotate
              ? 'bg-brand-500/25 text-brand-300 border-brand-500/40'
              : 'bg-slate-900/90 text-slate-300 border-white/10 hover:text-white hover:bg-slate-800'
          }`}
          aria-label={autoRotate ? 'Pause Auto-Rotation' : 'Start Auto-Rotation'}
          title={autoRotate ? 'Pause Auto-Rotation' : 'Start Auto-Rotation'}
        >
          <RotateCw className={`w-3.5 h-3.5 ${autoRotate && !renderingPaused ? 'animate-spin' : ''}`} />
        </button>

        <button
          type="button"
          onClick={() => setWireframe(!wireframe)}
          className={`px-2 py-1 rounded-xl text-[11px] font-semibold border backdrop-blur-md shadow-md cursor-pointer transition-colors ${
            wireframe
              ? 'bg-brand-500 text-white border-brand-500'
              : 'bg-slate-900/90 text-slate-300 border-white/10 hover:text-white hover:bg-slate-800'
          }`}
          title="Toggle CAD Wireframe Mesh"
        >
          Wireframe
        </button>

        <button
          type="button"
          onClick={() => setIsFullscreen(!isFullscreen)}
          className="p-1.5 rounded-xl text-xs font-semibold border border-white/10 bg-slate-900/90 text-slate-300 hover:text-white hover:bg-slate-800 backdrop-blur-md shadow-md cursor-pointer transition-colors"
          aria-label={isFullscreen ? 'Exit Fullscreen' : 'Enter Fullscreen'}
          title={isFullscreen ? 'Exit Fullscreen' : 'Fullscreen CAD Viewport'}
        >
          {isFullscreen ? <Minimize2 className="w-3.5 h-3.5 text-amber-400" /> : <Maximize2 className="w-3.5 h-3.5" />}
        </button>
      </div>

      {/* Model Status Tag */}
      <div className="absolute bottom-2.5 left-2.5 z-10 flex items-center gap-1.5 px-2.5 py-1 rounded-xl bg-slate-900/90 border border-white/10 text-[11px] font-semibold text-slate-200 backdrop-blur-md shadow-md max-w-[55%] truncate">
        <span className={`w-2 h-2 rounded-full flex-shrink-0 ${renderingPaused ? 'bg-amber-400' : 'bg-emerald-500 animate-pulse'}`}></span>
        <span className="truncate">{renderingPaused ? `${productName} (Paused)` : productName}</span>
      </div>

      {/* Mesh Specs */}
      <div className="absolute bottom-2.5 right-2.5 z-10 px-2.5 py-1 rounded-xl bg-slate-900/90 border border-white/10 text-[10px] text-slate-300 font-mono backdrop-blur-md shadow-md">
        {meshStats ? (
          <span>
            {(meshStats.vertex_count || meshStats.vertexCount || meshStats.vertices)?.toLocaleString() || '—'} Verts •{' '}
            {(meshStats.face_count || meshStats.faceCount || meshStats.faces || meshStats.triangles)?.toLocaleString() || '—'} Faces
          </span>
        ) : (
          <span>Three.js CAD Engine</span>
        )}
      </div>
    </div>
  );
}
