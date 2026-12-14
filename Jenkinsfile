// ---------------------------------------------------------------------------
// Kavora CI/CD pipeline
//   GitHub push --(webhook)--> Jenkins
//     -> unit tests (in Docker) -> build image (trains + bundles the model)
//     -> model quality gate -> [Trivy scan] -> push to Docker Hub
//     -> Ansible deploys to Kubernetes (zero-downtime rolling update)
//     -> smoke test, automatic rollback on failure
// ---------------------------------------------------------------------------
pipeline {
  agent any

  options {
    timestamps()
    ansiColor('xterm')
    disableConcurrentBuilds()
    buildDiscarder(logRotator(numToKeepStr: '20'))
    timeout(time: 60, unit: 'MINUTES')
  }

  parameters {
    choice(name: 'DEPLOY_SCOPE', choices: ['full', 'app'],
           description: 'full = converge the whole platform (Vault, PostgreSQL, ELK, app); app = application only')
    booleanParam(name: 'SECURITY_SCAN', defaultValue: false, description: 'Scan the image with Trivy (DevSecOps)')
  }

  environment {
    IMAGE_REPO = "${env.DOCKERHUB_USER}/kavora"
  }

  stages {
    stage('Checkout') {
      steps {
        checkout scm
        script {
          env.GIT_SHORT   = sh(returnStdout: true, script: 'git rev-parse --short=8 HEAD').trim()
          env.IMAGE_TAG   = "${env.BUILD_NUMBER}-${env.GIT_SHORT}"
          env.APP_VERSION = sh(returnStdout: true, script: '''grep -oP '__version__ = "\\K[^"]+' kavora/__init__.py''').trim()
          env.NODE_IP     = sh(returnStdout: true,
                               script: '''kubectl get nodes -o jsonpath='{.items[0].status.addresses[?(@.type=="InternalIP")].address}' ''').trim()
          currentBuild.displayName = "#${env.BUILD_NUMBER} v${env.APP_VERSION} (${env.GIT_SHORT})"
        }
        echo "Release ${env.APP_VERSION} -> image ${env.IMAGE_REPO}:${env.IMAGE_TAG}, cluster node ${env.NODE_IP}"
      }
    }

    stage('Unit Tests') {
      steps {
        sh 'docker build --target test -t kavora-test:${IMAGE_TAG} .'
        sh 'docker run --name kavora-test-${BUILD_NUMBER} kavora-test:${IMAGE_TAG}'
      }
      post {
        always {
          sh '''
            mkdir -p reports
            docker cp kavora-test-${BUILD_NUMBER}:/tmp/reports/junit.xml reports/junit.xml || true
            docker rm -f kavora-test-${BUILD_NUMBER} || true
          '''
          junit allowEmptyResults: true, testResults: 'reports/junit.xml'
        }
      }
    }

    stage('Build Image') {
      steps {
        sh '''
          docker build --target runtime \
            --build-arg BUILD_NUMBER=${BUILD_NUMBER} \
            --build-arg GIT_COMMIT=${GIT_SHORT} \
            -t ${IMAGE_REPO}:${IMAGE_TAG} -t ${IMAGE_REPO}:latest .
        '''
      }
    }

    stage('Model Quality Gate') {
      steps {
        // the model baked into the image must clear the quality floor;
        // it is compared with the champion currently serving production
        sh '''
          docker rm -f kavora-gate-${BUILD_NUMBER} 2>/dev/null || true
          docker run --name kavora-gate-${BUILD_NUMBER} --network minikube ${IMAGE_REPO}:${IMAGE_TAG} \
            python -m kavora.ml.ci_gate --champion-url http://${NODE_IP}:30080 --report /tmp/gate-report.json
        '''
      }
      post {
        always {
          sh '''
            docker cp kavora-gate-${BUILD_NUMBER}:/tmp/gate-report.json reports/gate-report.json || true
            docker rm -f kavora-gate-${BUILD_NUMBER} || true
          '''
          archiveArtifacts artifacts: 'reports/gate-report.json', allowEmptyArchive: true
        }
      }
    }

    stage('Security Scan') {
      when { expression { params.SECURITY_SCAN } }
      steps {
        sh '''
          docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v trivy-cache:/root/.cache \
            aquasec/trivy:0.57.1 image --severity HIGH,CRITICAL --exit-code 0 --no-progress ${IMAGE_REPO}:${IMAGE_TAG}
        '''
      }
    }

    stage('Push to Docker Hub') {
      steps {
        withCredentials([usernamePassword(credentialsId: 'dockerhub', usernameVariable: 'DH_USER', passwordVariable: 'DH_TOKEN')]) {
          sh '''
            echo "$DH_TOKEN" | docker login -u "$DH_USER" --password-stdin
            docker push ${IMAGE_REPO}:${IMAGE_TAG}
            docker push ${IMAGE_REPO}:latest
          '''
        }
      }
      post { always { sh 'docker logout || true' } }
    }

    stage('Deploy to Kubernetes (Ansible)') {
      steps {
        dir('ansible') {
          script {
            def tags = params.DEPLOY_SCOPE == 'app' ? '--tags app' : ''
            sh """
              ansible-playbook site.yml ${tags} \
                -e kavora_image=docker.io/${IMAGE_REPO}:${IMAGE_TAG} \
                -e build_number=${BUILD_NUMBER} \
                -e git_commit=${GIT_SHORT}
            """
          }
        }
      }
    }

    stage('Smoke Test') {
      steps {
        script {
          try {
            sh '''
              URL=http://${NODE_IP}:30080
              echo "waiting for build ${BUILD_NUMBER} to serve traffic at $URL"
              for i in $(seq 1 60); do
                B=$(curl -sf $URL/api/v1/info | jq -r .build || true)
                [ "$B" = "${BUILD_NUMBER}" ] && break
                sleep 5
              done
              # every request must now hit the new release
              for i in $(seq 1 10); do
                curl -sf $URL/api/v1/info | jq -e ".build == \\"${BUILD_NUMBER}\\"" >/dev/null
              done
              curl -sf $URL/health/deep
              echo
              curl -sf -X POST $URL/api/v1/predict -H 'Content-Type: application/json' -d '{
                "amount": 1890, "hour": 3, "distance_from_home_km": 412, "distance_from_last_txn_km": 380,
                "ratio_to_median_purchase": 9.4, "repeat_retailer": false, "used_chip": false, "used_pin": false,
                "online_order": true, "txn_count_1h": 4, "merchant_category": "electronics"}' | jq .
            '''
          } catch (err) {
            echo 'Smoke test failed - rolling back to the previous release'
            sh 'kubectl -n kavora rollout undo deployment/kavora-api && kubectl -n kavora rollout status deployment/kavora-api --timeout=300s'
            error("Release ${env.IMAGE_TAG} rolled back: ${err}")
          }
        }
      }
    }
  }

  post {
    success {
      echo "Kavora ${env.APP_VERSION} build #${env.BUILD_NUMBER} is live - dashboard http://localhost:8000"
    }
    always {
      sh 'docker image rm kavora-test:${IMAGE_TAG} 2>/dev/null || true'
    }
  }
}
